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
import ast
import io
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any
from unittest import mock
from urllib.error import HTTPError, URLError

import pytest

from scripts import change_detector
from superset.utils import json

# The real git lookup, kept before the autouse fixture below replaces it.
_fetch_changed_files_git = change_detector.fetch_changed_files_git


@pytest.fixture(autouse=True)
def _no_git_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests exercise the GitHub API path unless they opt into git.

    The SHAs they use are made up, so a real git lookup would try to fetch
    them from the network before falling back.
    """
    monkeypatch.setattr(
        change_detector, "fetch_changed_files_git", lambda *a, **k: None
    )


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(  # noqa: S603
        ["git", "-C", str(repo), *args],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _commit(repo: Path, files: dict[str, str | None], message: str) -> str:
    """Writes (or, for None, deletes) files, commits them, returns the SHA."""
    for name, content in files.items():
        path = repo / name
        if content is None:
            path.unlink()
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
    _git(repo, "add", "-A")
    _git(repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", message)
    return _git(repo, "rev-parse", "HEAD")


@pytest.fixture
def git_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    monkeypatch.chdir(repo)
    return repo


def test_git_lists_files_changed_between_two_commits(git_repo: Path) -> None:
    base = _commit(git_repo, {"superset/a.py": "a", "docs/b.md": "b"}, "base")
    _commit(git_repo, {"superset/a.py": "a2"}, "middle")
    head = _commit(
        git_repo, {"superset-frontend/c.tsx": "c", "docs/b.md": None}, "head"
    )

    files = _fetch_changed_files_git(base, head)

    assert sorted(files or []) == [
        "docs/b.md",
        "superset-frontend/c.tsx",
        "superset/a.py",
    ]


def test_git_lists_both_paths_of_a_rename(git_repo: Path) -> None:
    """Moving a file out of a watched directory must still trigger its group."""
    content = "content " * 20
    base = _commit(git_repo, {"superset/a.py": content}, "base")
    head = _commit(git_repo, {"superset/a.py": None, "docs/a.py": content}, "move")

    assert sorted(_fetch_changed_files_git(base, head) or []) == [
        "docs/a.py",
        "superset/a.py",
    ]


def test_git_returns_none_when_a_commit_cannot_be_fetched(git_repo: Path) -> None:
    """No `origin` remote, so the fetch fails and the caller uses the API."""
    head = _commit(git_repo, {"a.txt": "a"}, "only")

    assert _fetch_changed_files_git("f" * 40, head, fetch=("f" * 40,)) is None


def test_git_lists_non_ascii_paths_unquoted(git_repo: Path) -> None:
    """Quoted paths ("superset/\\351...py") would match no group."""
    base = _commit(git_repo, {"a.txt": "a"}, "base")
    head = _commit(git_repo, {"superset/猛玛.py": "x"}, "head")

    files = _fetch_changed_files_git(base, head) or []

    assert files == ["superset/猛玛.py"]
    assert change_detector.detect_languages(files) == ["python"]


def test_git_lists_paths_with_quotes_and_tabs_verbatim(git_repo: Path) -> None:
    """Even with core.quotePath=false, git quotes these unless -z is used."""
    base = _commit(git_repo, {"a.txt": "a"}, "base")
    head = _commit(git_repo, {'superset/it\'s "a"\tb.py': "x"}, "head")

    files = _fetch_changed_files_git(base, head) or []

    assert files == ['superset/it\'s "a"\tb.py']
    assert change_detector.detect_languages(files) == ["python"]


def _shallow_clone(
    tmp_path: Path, origin: Path, monkeypatch: pytest.MonkeyPatch
) -> Path:
    clone = tmp_path / "clone"
    subprocess.run(  # noqa: S603
        ["git", "clone", "-q", "--depth=1", f"file://{origin}", str(clone)],  # noqa: S607
        check=True,
    )
    monkeypatch.chdir(clone)
    return clone


def test_git_fetches_missing_parents_in_a_shallow_clone(
    git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A depth-1 checkout lacks `sha^1`; the fetch brings it in, so git answers
    instead of falling back to the API."""
    base = _commit(git_repo, {"docs/a.md": "a"}, "base")
    head = _commit(git_repo, {"superset/b.py": "b"}, "head")
    clone = _shallow_clone(tmp_path, git_repo, monkeypatch)
    assert not change_detector._has_commit(f"{head}^1")

    files = _fetch_changed_files_git(f"{head}^1", head, fetch=(head,))

    assert files == ["superset/b.py"]
    assert _git(clone, "rev-parse", f"{head}^1") == base
    assert _git(clone, "rev-parse", "--is-shallow-repository") == "true"


def test_git_fetches_an_unknown_base_commit(
    git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A push's `before` commit isn't in a depth-1 checkout of `after`."""
    before = _commit(git_repo, {"docs/a.md": "a"}, "before")
    _commit(git_repo, {"superset/b.py": "b"}, "middle")
    after = _commit(git_repo, {"superset-frontend/c.ts": "c"}, "after")
    _shallow_clone(tmp_path, git_repo, monkeypatch)
    assert not change_detector._has_commit(before)

    files = _fetch_changed_files_git(before, after, fetch=(before, after))

    assert sorted(files or []) == ["superset-frontend/c.ts", "superset/b.py"]


def test_git_keeps_a_full_clone_full(
    git_repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Workflows that check out with fetch-depth: 0 must not become shallow."""
    base = _commit(git_repo, {"docs/a.md": "a"}, "base")
    clone = tmp_path / "full"
    subprocess.run(  # noqa: S603
        ["git", "clone", "-q", f"file://{git_repo}", str(clone)],  # noqa: S607
        check=True,
    )
    head = _commit(git_repo, {"superset/b.py": "b"}, "head")
    monkeypatch.chdir(clone)

    files = _fetch_changed_files_git(base, head, fetch=(head,))

    assert files == ["superset/b.py"]
    assert _git(clone, "rev-parse", "--is-shallow-repository") == "false"


def test_main_pr_uses_git_and_skips_the_api(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The merge commit's first parent is the base branch, so the PR diff is
    `sha^1..sha` and the GitHub API is never called."""
    output_file = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output_file))
    monkeypatch.setenv("GITHUB_REF", "refs/pull/123/merge")
    git_mock = mock.MagicMock(return_value=["superset/foo.py"])
    monkeypatch.setattr(change_detector, "fetch_changed_files_git", git_mock)

    with mock.patch.object(change_detector, "fetch_files_github_api") as api_mock:
        change_detector.main("pull_request", "merge-sha", "apache/superset")

    git_mock.assert_called_once_with("merge-sha^1", "merge-sha", fetch=("merge-sha",))
    api_mock.assert_not_called()
    output = output_file.read_text()
    assert "python=true" in output
    assert "frontend=true" not in output


def test_main_pr_falls_back_to_the_api_when_git_cannot_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    output_file = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output_file))
    monkeypatch.setenv("GITHUB_REF", "refs/pull/123/merge")

    with mock.patch.object(
        change_detector,
        "fetch_files_github_api",
        return_value=[{"filename": "superset-frontend/src/foo.tsx"}],
    ) as api_mock:
        change_detector.main("pull_request", "merge-sha", "apache/superset")

    api_mock.assert_called_once_with(
        "https://api.github.com/repos/apache/superset/pulls/123/files?per_page=100"
    )
    assert "frontend=true" in output_file.read_text()


def test_main_push_uses_git_for_the_push_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    event_file = tmp_path / "github-event.json"
    event_file.write_text(json.dumps({"before": "before-sha", "after": "after-sha"}))
    output_file = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_file))
    monkeypatch.setenv("GITHUB_OUTPUT", str(output_file))
    git_mock = mock.MagicMock(return_value=["docs/page.md"])
    monkeypatch.setattr(change_detector, "fetch_changed_files_git", git_mock)

    with mock.patch.object(change_detector, "fetch_files_github_api") as api_mock:
        change_detector.main("push", "after-sha", "apache/superset")

    git_mock.assert_called_once_with(
        "before-sha", "after-sha", fetch=("before-sha", "after-sha")
    )
    api_mock.assert_not_called()
    assert "docs=true" in output_file.read_text()


def _make_response(body: bytes) -> mock.MagicMock:
    """Builds a mock that mimics urlopen's context-manager response."""
    response: mock.MagicMock = mock.MagicMock()
    response.__enter__.return_value.read.return_value = body
    return response


def test_fetch_retries_transient_error_then_succeeds() -> None:
    payload: list[dict[str, str]] = [{"filename": "superset/foo.py"}]
    side_effects: list[object] = [
        HTTPError("http://api", 500, "Server Error", {}, None),  # type: ignore
        HTTPError("http://api", 502, "Bad Gateway", {}, None),  # type: ignore
        _make_response(b'[{"filename": "superset/foo.py"}]'),
    ]
    with (
        mock.patch.object(
            change_detector, "urlopen", side_effect=side_effects
        ) as urlopen_mock,
        mock.patch.object(change_detector.time, "sleep") as sleep_mock,
    ):
        result = change_detector.fetch_files_github_api("http://api")

    assert result == payload
    assert urlopen_mock.call_count == 3
    assert sleep_mock.call_count == 2


def test_fetch_retries_rate_limit_then_succeeds() -> None:
    side_effects: list[object] = [
        HTTPError("http://api", 429, "Too Many Requests", {}, None),  # type: ignore
        _make_response(b"[]"),
    ]
    with (
        mock.patch.object(
            change_detector, "urlopen", side_effect=side_effects
        ) as urlopen_mock,
        mock.patch.object(change_detector.time, "sleep") as sleep_mock,
    ):
        result = change_detector.fetch_files_github_api("http://api")

    assert result == []
    assert urlopen_mock.call_count == 2
    assert sleep_mock.call_count == 1


def test_fetch_does_not_retry_client_error() -> None:
    with (
        mock.patch.object(
            change_detector,
            "urlopen",
            side_effect=HTTPError("http://api", 404, "Not Found", {}, None),  # type: ignore
        ) as urlopen_mock,
        mock.patch.object(change_detector.time, "sleep") as sleep_mock,
    ):
        with pytest.raises(HTTPError):
            change_detector.fetch_files_github_api("http://api")

    assert urlopen_mock.call_count == 1
    assert sleep_mock.call_count == 0


def test_fetch_gives_up_after_max_retries() -> None:
    with (
        mock.patch.object(
            change_detector, "urlopen", side_effect=URLError("connection reset")
        ) as urlopen_mock,
        mock.patch.object(change_detector.time, "sleep"),
    ):
        with pytest.raises(URLError):
            change_detector.fetch_files_github_api("http://api")

    assert urlopen_mock.call_count == change_detector.MAX_RETRIES


def _read_timeout_response() -> mock.MagicMock:
    """A response that connects, then times out while its body is read.

    urllib wraps a connect timeout in URLError, but lets one raised while
    reading the response through as a bare TimeoutError.
    """
    response: mock.MagicMock = mock.MagicMock()
    response.__enter__.return_value.read.side_effect = TimeoutError(
        "The read operation timed out"
    )
    return response


def test_fetch_retries_a_read_timeout_then_succeeds() -> None:
    side_effects: list[object] = [
        _read_timeout_response(),
        _make_response(b"[]"),
    ]
    with (
        mock.patch.object(
            change_detector, "urlopen", side_effect=side_effects
        ) as urlopen_mock,
        mock.patch.object(change_detector.time, "sleep") as sleep_mock,
    ):
        result = change_detector.fetch_files_github_api("http://api")

    assert result == []
    assert urlopen_mock.call_count == 2
    assert sleep_mock.call_count == 1


def test_fetch_gives_up_on_read_timeouts_after_max_retries() -> None:
    with (
        mock.patch.object(
            change_detector,
            "urlopen",
            side_effect=lambda *args, **kwargs: _read_timeout_response(),
        ) as urlopen_mock,
        mock.patch.object(change_detector.time, "sleep"),
    ):
        with pytest.raises(TimeoutError):
            change_detector.fetch_files_github_api("http://api")

    assert urlopen_mock.call_count == change_detector.MAX_RETRIES


def _http_error(
    status: int, headers: dict[str, str] | None = None, body: bytes = b""
) -> HTTPError:
    """Builds an HTTPError carrying headers and a readable body, as urllib does."""
    return HTTPError(
        "http://api",
        status,
        "Forbidden",
        headers or {},  # type: ignore[arg-type]
        io.BytesIO(body),
    )


def test_fetch_does_not_retry_a_permission_denied_403() -> None:
    """A missing token scope is deterministic; retrying only delays the failure."""
    error = _http_error(
        403,
        headers={"x-ratelimit-remaining": "4998"},
        body=b'{"message": "Resource not accessible by integration"}',
    )
    with (
        mock.patch.object(
            change_detector, "urlopen", side_effect=error
        ) as urlopen_mock,
        mock.patch.object(change_detector.time, "sleep") as sleep_mock,
    ):
        with pytest.raises(HTTPError):
            change_detector.fetch_files_github_api("http://api")

    assert urlopen_mock.call_count == 1
    sleep_mock.assert_not_called()


def test_fetch_retries_a_rate_limited_403() -> None:
    """GitHub signals rate limiting with 403 and an exhausted remaining count."""
    side_effects: list[object] = [
        _http_error(403, headers={"x-ratelimit-remaining": "0"}),
        _make_response(b'[{"filename": "superset/foo.py"}]'),
    ]
    with (
        mock.patch.object(change_detector, "urlopen", side_effect=side_effects),
        mock.patch.object(change_detector.time, "sleep"),
    ):
        result = change_detector.fetch_files_github_api("http://api")

    assert result == [{"filename": "superset/foo.py"}]


def test_fetch_reports_the_api_error_message(capsys) -> None:
    """The response body names the cause; without it a 403 is unactionable."""
    error = _http_error(
        403,
        headers={"x-ratelimit-remaining": "4998"},
        body=b'{"message": "Resource not accessible by integration"}',
    )
    with mock.patch.object(change_detector, "urlopen", side_effect=error):
        with pytest.raises(HTTPError):
            change_detector.fetch_files_github_api("http://api")

    assert "Resource not accessible by integration" in capsys.readouterr().out


def test_image_tag_compose_changes_trigger_python_tests() -> None:
    assert change_detector.detect_changes(
        ["docker-compose-image-tag.yml"],
        change_detector.PATTERNS["python"],
    )


@pytest.mark.parametrize(
    "path",
    [
        "superset-frontend/src/features/canvas/gridCases.json",
        "superset-frontend/src/dashboard/util/tabUrlNamesCases.json",
        "superset-frontend/packages/superset-ui-core/src/chart/types/VizType.ts",
        "superset-frontend/plugins/preset-chart-deckgl/src/preset.ts",
        "superset-frontend/src/visualizations/presets/MainPreset.ts",
        "superset-frontend/src/setup/setupPlugins.ts",
        "superset-frontend/src/setup/setupPluginsExtra.ts",
    ],
)
def test_shared_test_fixtures_trigger_python_tests(path: str) -> None:
    """Python tests read these frontend files, so editing one alone must
    still run them."""
    assert change_detector.detect_changes([path], change_detector.PATTERNS["python"])


@pytest.mark.parametrize(
    "path",
    [
        "docs/admin_docs/configuration/mcp-server.mdx",
        "docs/admin_docs/security/security.mdx",
        "docs/developer_docs/extensions/mcp.md",
        "docs/docs/using-superset/using-ai-with-superset.mdx",
        "docs/scripts/generate-database-docs.mjs",
        "docs/static/resources/openapi.json",
    ],
)
def test_docs_read_by_python_tests_trigger_python_tests(path: str) -> None:
    """Docs-only edits must run the Python tests that read those files."""
    assert change_detector.detect_changes([path], change_detector.PATTERNS["python"])


def test_unrelated_docs_do_not_trigger_python_tests() -> None:
    """Keep unrelated prose edits out of the Python test group."""
    assert not change_detector.detect_changes(
        ["docs/admin_docs/configuration/cache.mdx"],
        change_detector.PATTERNS["python"],
    )


def test_docker_workflow_changes_trigger_docker_build() -> None:
    """A change to only the docker-build workflow file itself (no
    Dockerfile/docker-compose/app-code changes) must still be classified as
    "docker", or docker-build's job-level `if:` skips the job entirely and a
    broken workflow edit -- including to the vulnerability scan step it
    runs -- is never actually exercised on merge."""
    assert change_detector.detect_changes(
        [".github/workflows/docker.yml"],
        change_detector.PATTERNS["docker"],
    )


def test_python_checks_workflow_changes_trigger_extensions_cli_tests() -> None:
    """The extensions CLI tests are steps of superset-python-checks.yml, so a
    change to only that workflow must still set the superset-extensions-cli
    group, or the steps it gates never run on the PR that edits them."""
    assert change_detector.detect_changes(
        [".github/workflows/superset-python-checks.yml"],
        change_detector.PATTERNS["superset-extensions-cli"],
    )


def test_grype_config_changes_trigger_docker_build() -> None:
    """A change to only `.grype.yaml` (the vulnerability-scan config) must
    still be classified as "docker", or an accidental broad exclusion in it
    goes unexercised by CI until it reaches master."""
    assert change_detector.detect_changes(
        [".grype.yaml"],
        change_detector.PATTERNS["docker"],
    )


@pytest.mark.parametrize(
    "path",
    [
        "requirements/base.txt",
        "pyproject.toml",
        "setup.py",
        "superset-core/pyproject.toml",
        "superset-extensions-cli/pyproject.toml",
        "superset-frontend/package.json",
        "superset-frontend/package-lock.json",
        "superset-frontend/packages/superset-ui-core/package.json",
        "superset-frontend/.npmrc",
        "superset-websocket/package-lock.json",
        "scripts/docker-build-plan.sh",
        "scripts/docker-build-extra-flags.sh",
        "scripts/docker-publish-guard.sh",
        ".github/actions/setup-docker/action.yml",
        ".github/actions/setup-supersetbot/action.yml",
        ".dockerignore",
        "superset-frontend/webpack.config.js",
        "superset-frontend/webpack.proxy-config.js",
        "superset-frontend/babel.config.js",
        "superset-frontend/tsconfig.json",
    ],
)
def test_dependency_manifests_trigger_pr_docker_build(path: str) -> None:
    assert change_detector.detect_changes(
        [path], change_detector.PATTERNS["docker-deps"]
    )


@pytest.mark.parametrize(
    "path",
    [
        "superset/views/core.py",
        "superset-frontend/src/views/App.tsx",
        "superset-frontend/packages/superset-ui-core/src/index.ts",
        "tests/unit_tests/conftest.py",
        "superset-frontend/src/webpack.config.js",
        "superset-frontend/packages/superset-ui-core/tsconfig.json",
        "scripts/docker-build-plan.sh.bak",
        ".github/actions/setup-backend/action.yml",
    ],
)
def test_app_code_does_not_trigger_pr_docker_build(path: str) -> None:
    assert not change_detector.detect_changes(
        [path],
        [*change_detector.PATTERNS["docker"], *change_detector.PATTERNS["docker-deps"]],
    )


@pytest.mark.parametrize(
    ("job", "expected"),
    [
        # One reference for the pull_request branch, one for the push branch.
        ("docker-build", 2),
        # Runs on master pushes only.
        ("docker-build-arm64", 1),
    ],
)
def test_docker_jobs_build_on_docker_deps_for_every_event(
    job: str, expected: int
) -> None:
    """A push changing only a "docker-deps" path (`.dockerignore`, `MANIFEST.in`,
    ...) matches none of python/frontend/docker, so the image jobs have to read
    the group themselves on pushes as well as on pull requests."""
    # pylint: disable=import-outside-toplevel
    import yaml

    workflow = yaml.safe_load(
        (
            Path(change_detector.__file__).parents[1] / ".github/workflows/docker.yml"
        ).read_text(encoding="utf-8")
    )
    condition = workflow["jobs"][job]["if"]
    assert condition.count("needs.setup.outputs.docker-deps == 'true'") == expected


def test_fetch_changed_files_push_uses_full_push_range() -> None:
    changed_files = [
        {"filename": "superset/foo.py"},
        {"filename": "superset-frontend/src/foo.tsx"},
    ]

    with mock.patch.object(
        change_detector,
        "fetch_files_github_api",
        return_value={"files": changed_files},
    ) as fetch_mock:
        result = change_detector.fetch_changed_files_push(
            "apache/superset",
            "after-sha",
            "before-sha",
        )

    assert result == [
        "superset/foo.py",
        "superset-frontend/src/foo.tsx",
    ]

    fetch_mock.assert_called_once_with(
        "https://api.github.com/repos/apache/superset/compare/before-sha...after-sha"
    )


def test_get_push_event_returns_empty_without_event_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Local runs have no event file, so there is no `before` to compare from."""
    monkeypatch.delenv("GITHUB_EVENT_PATH", raising=False)

    assert change_detector.get_push_event() == {}


def test_get_push_event_reads_event_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The webhook payload GitHub writes to GITHUB_EVENT_PATH is returned as-is."""
    event = {"before": "before-sha", "after": "after-sha", "forced": False}
    event_file = tmp_path / "github-event.json"
    event_file.write_text(json.dumps(event))
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_file))

    assert change_detector.get_push_event() == event


def test_main_push_detects_changes_from_multiple_commits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The push range is `before...after`: the final commit only touches the
    frontend, yet python must be detected from the earlier commit. A revert to
    the parent-only compare fails the python assertion."""
    event_file = tmp_path / "github-event.json"
    event_file.write_text(json.dumps({"before": "before-sha", "after": "after-sha"}))
    output_file = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_file))
    monkeypatch.setenv("GITHUB_OUTPUT", str(output_file))

    responses = {
        "https://api.github.com/repos/apache/superset/compare/before-sha...after-sha": {
            "files": [
                {"filename": "superset/foo.py"},
                {"filename": "superset-frontend/src/foo.tsx"},
            ]
        },
        "https://api.github.com/repos/apache/superset/commits/after-sha": {
            "parents": [{"sha": "parent-sha"}]
        },
        "https://api.github.com/repos/apache/superset/compare/parent-sha...after-sha": {
            "files": [{"filename": "superset-frontend/src/foo.tsx"}]
        },
    }
    with mock.patch.object(
        change_detector,
        "fetch_files_github_api",
        side_effect=lambda url: responses[url],
    ):
        change_detector.main("push", "after-sha", "apache/superset")

    output = output_file.read_text()
    assert "python=true" in output
    assert "frontend=true" in output


def test_main_push_without_event_file_compares_against_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Local runs have no event file, so the parent-only compare is kept."""
    output_file = tmp_path / "github-output"
    monkeypatch.delenv("GITHUB_EVENT_PATH", raising=False)
    monkeypatch.setenv("GITHUB_OUTPUT", str(output_file))

    responses = {
        "https://api.github.com/repos/apache/superset/commits/after-sha": {
            "parents": [{"sha": "parent-sha"}]
        },
        "https://api.github.com/repos/apache/superset/compare/parent-sha...after-sha": {
            "files": [{"filename": "superset-frontend/src/foo.tsx"}]
        },
    }
    with mock.patch.object(
        change_detector,
        "fetch_files_github_api",
        side_effect=lambda url: responses[url],
    ):
        change_detector.main("push", "after-sha", "apache/superset")

    output = output_file.read_text()
    assert "frontend=true" in output
    assert "python=true" not in output


@pytest.mark.parametrize(
    "event",
    [
        pytest.param(
            {"before": "a" * 40, "after": "b" * 40, "forced": True},
            id="forced-push",
        ),
        pytest.param(
            {"before": change_detector.ZERO_SHA, "after": "b" * 40, "forced": False},
            id="new-branch-first-push",
        ),
    ],
)
def test_main_push_assumes_all_changed_for_forced_or_new_branch_push(
    event: dict[str, object], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A force push rewrites history, so `before...after` can skip real changes,
    and a zero `before` has no base to compare against. Both must run every
    group and every language without calling the GitHub API."""
    event_file = tmp_path / "github-event.json"
    event_file.write_text(json.dumps(event))
    output_file = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_file))
    monkeypatch.setenv("GITHUB_OUTPUT", str(output_file))

    with mock.patch.object(change_detector, "fetch_files_github_api") as fetch_mock:
        change_detector.main("push", "b" * 40, "apache/superset")

    fetch_mock.assert_not_called()
    output = output_file.read_text().splitlines()
    for group in change_detector.PATTERNS:
        assert f"{group}=true" in output
    assert 'languages=["javascript", "python"]' in output


@pytest.mark.parametrize(
    "path",
    [
        "superset/coordination/cache_backend.py",
        "superset/utils/cache_manager.py",
        "superset/semantic_layers/cache_repository.py",
    ],
)
def test_lease_backend_changes_trigger_semantic_cache_coordination(path: str) -> None:
    """The real-Redis coordination job must run for the owner-token lease code
    it exercises, which lives outside the semantic_layers package."""
    assert change_detector.detect_changes(
        [path], change_detector.PATTERNS["semantic-layers"]
    )


@pytest.mark.parametrize(
    "path",
    [
        "superset/db_engine_specs/presto.py",
        "superset/sql/parse.py",
        "superset/models/core.py",
        "superset/connectors/sqla/models.py",
        "superset/common/query_context_processor.py",
        "superset/sqllab/sql_json_executer.py",
        "superset/sql_validators/presto_db.py",
        "superset/jinja_context.py",
        "superset/commands/chart/data/get_data_command.py",
        "superset/commands/sql_lab/execute.py",
        "superset/commands/chart/query_context_builder.py",
        "superset/commands/database/validate_sql.py",
        "tests/integration_tests/fixtures/query_context.py",
        "requirements/base.txt",
        "tests/integration_tests/charts/data/api_tests.py",
        ".github/workflows/superset-python-presto-hive.yml",
        ".github/workflows/bashlib.sh",
        "superset/databases/api.py",
        "tests/conftest.py",
        "tests/common/query_context_generator.py",
        "tests/example_data/data_loading/pandas/pandas_data_loader.py",
        "tests/integration_tests/base_tests.py",
        "tests/integration_tests/test_app.py",
        "tests/integration_tests/constants.py",
        "tests/integration_tests/fixtures/birth_names_dashboard.py",
        "tests/integration_tests/fixtures/energy_dashboard.py",
    ],
)
def test_engine_flow_changes_trigger_presto_hive(path: str) -> None:
    """The Presto/Hive legs run on pull requests for what they exercise."""
    assert change_detector.detect_changes(
        [path], change_detector.PATTERNS["db-engines"]
    )


@pytest.mark.parametrize(
    "path",
    [
        "superset/mcp_service/chart/tool/get_chart_info.py",
        "superset/dashboards/api.py",
        "tests/unit_tests/dao/base_dao_test.py",
    ],
)
def test_unrelated_python_changes_skip_presto_hive(path: str) -> None:
    """Python changes outside the group leave the legs to the master push."""
    assert change_detector.detect_changes([path], change_detector.PATTERNS["python"])
    assert not change_detector.detect_changes(
        [path], change_detector.PATTERNS["db-engines"]
    )


@pytest.mark.parametrize(
    "path",
    [
        # Paths touched by pull requests that failed on MySQL or SQLite only
        # (September to December 2026).
        "superset/migrations/versions/2026-10-16_00-00_b54f3bd8e69_tag.py",
        "superset/models/helpers.py",
        "superset/models/slice.py",
        "superset/connectors/sqla/models.py",
        "superset/sql/parse.py",
        "superset/db_engine_specs/base.py",
        "superset/daos/report.py",
        "superset/commands/report/execute.py",
        "superset/commands/security/import_roles.py",
        "superset/security/manager.py",
        "superset/key_value/types.py",
        "superset/commands/distributed_lock/acquire.py",
        # Other code that branches on the dialect, or that the legs run
        # through `superset init` and `load-test-users` before pytest.
        "superset/commands/database/utils.py",
        "superset/security/guest_token.py",
        "superset/tags/models.py",
        "superset/initialization/__init__.py",
        "superset/cli/test.py",
        "superset/versioning/queries.py",
        "superset/tasks/utils.py",
        "superset/semantic_layers/execution.py",
        "superset/integrations/teams/models.py",
        "superset/utils/database.py",
        "superset/utils/metadata.py",
        # The integration tests themselves: some run on one backend only.
        "tests/integration_tests/query_context_tests.py",
        "tests/integration_tests/dashboards/api_tests.py",
        # Dependencies and the suite's own setup.
        "requirements/base.txt",
        "pyproject.toml",
        "superset/config.py",
        "scripts/python_tests.sh",
        "tests/integration_tests/conftest.py",
        ".github/workflows/superset-python-integrationtest.yml",
        ".github/workflows/bashlib.sh",
    ],
)
def test_backend_sensitive_changes_trigger_mysql_sqlite(path: str) -> None:
    """The MySQL and SQLite legs run on pull requests for these paths."""
    # Both jobs also need the "python-app" output, so the group has to sit
    # inside it.
    assert change_detector.detect_changes(
        [path], change_detector.PATTERNS["python-app"]
    )
    assert change_detector.detect_changes(
        [path], change_detector.PATTERNS["db-backends"]
    )


@pytest.mark.parametrize(
    "path",
    [
        "superset/mcp_service/chart/tool/get_chart_info.py",
        "superset/dashboards/api.py",
        "superset/charts/schemas.py",
    ],
)
def test_other_python_changes_skip_mysql_sqlite(path: str) -> None:
    """Other Python changes run Postgres only on pull requests."""
    assert change_detector.detect_changes(
        [path], change_detector.PATTERNS["python-app"]
    )
    assert not change_detector.detect_changes(
        [path], change_detector.PATTERNS["db-backends"]
    )


PRESTO_HIVE_MARKERS = re.compile(
    r"pytest\.mark\.(chart_data_flow|sql_json_flow|hive_engine_spec)\b"
)


def test_presto_hive_marked_tests_are_in_db_engines() -> None:
    """Every test file the Presto/Hive legs select by marker matches the group,
    so a PR that adds a marked test elsewhere doesn't skip the legs."""
    repo_root = Path(change_detector.__file__).resolve().parent.parent
    marked = sorted(
        path.relative_to(repo_root).as_posix()
        for path in (repo_root / "tests").rglob("*.py")
        if PRESTO_HIVE_MARKERS.search(path.read_text(encoding="utf-8"))
    )
    assert marked, "no marked tests found; did the markers get renamed?"
    missing = [
        path
        for path in marked
        if not change_detector.detect_changes(
            [path], change_detector.PATTERNS["db-engines"]
        )
    ]
    assert not missing, f"marked tests outside db-engines: {missing}"


# How code asks which backend the metadata database is: a comparison on the
# dialect's name, or a column type that varies by dialect.
DIALECT_CHECKS = re.compile(r"\bdialect\.name\b|\.with_variant\(")

# Files with a dialect check that the MySQL and SQLite legs don't have to run
# for, each with the reason.
DIALECT_CHECKS_OUTSIDE_DB_BACKENDS = {
    "superset/jinja_context.py": (
        "checks the dialect of the database a query runs on, and only for "
        "postgresql and duckdb"
    ),
}


def _dialect_check_gaps(allowed: dict[str, str]) -> tuple[list[str], list[str]]:
    """Returns the files under superset/ with a dialect check that are neither
    in "db-backends" nor in `allowed`, and the `allowed` entries that no
    longer need to be there (no dialect check left, or matched by the group)."""
    repo_root = Path(change_detector.__file__).resolve().parent.parent
    checked = {
        path.relative_to(repo_root).as_posix()
        for path in (repo_root / "superset").rglob("*.py")
        if DIALECT_CHECKS.search(path.read_text(encoding="utf-8"))
    }
    outside = {
        path
        for path in checked
        if not change_detector.detect_changes(
            [path], change_detector.PATTERNS["db-backends"]
        )
    }
    return sorted(outside - set(allowed)), sorted(set(allowed) - outside)


def test_dialect_checks_are_in_db_backends() -> None:
    """Every file under superset/ that checks the dialect matches the group
    or is listed with a reason, so a PR that adds a backend-specific branch
    elsewhere doesn't skip the MySQL and SQLite legs."""
    missing, stale = _dialect_check_gaps(DIALECT_CHECKS_OUTSIDE_DB_BACKENDS)
    assert not missing, (
        'Add these to PATTERNS["db-backends"] in scripts/change_detector.py, or '
        f"to DIALECT_CHECKS_OUTSIDE_DB_BACKENDS with a reason: {missing}"
    )
    assert not stale, f"Remove from DIALECT_CHECKS_OUTSIDE_DB_BACKENDS: {stale}"


def test_dialect_check_gaps_reports_unlisted_and_stale_entries() -> None:
    """An unlisted file is reported, and so is a listed file that is in the
    group or has no dialect check."""
    missing, stale = _dialect_check_gaps(
        {
            "superset/utils/core.py": "in the group",
            "superset/charts/schemas.py": "no dialect check",
        }
    )
    assert missing == ["superset/jinja_context.py"]
    assert stale == ["superset/charts/schemas.py", "superset/utils/core.py"]


REPORT_JOB = "report-master-db-leg-failures"

# Stands in for `gh`: logs each call on one line. The issue lookup returns the
# issues in GH_ISSUES (a JSON list, as `--json number,title` would), whatever
# the search terms, and runs them through the call's own `--jq` filter with
# the real `jq`. Each of the three calls fails when its GH_*_FAILS is set.
GH_STUB = """#!/bin/sh
printf '%s\\n' "$(printf '%s' "$*" | tr '\\n' ' ')" >> "$GH_LOG"
case "$1 $2" in
  "issue list")
    [ -z "${GH_LIST_FAILS:-}" ] || exit 1
    while [ "$#" -gt 0 ] && [ "$1" != "--jq" ]; do shift; done
    printf '%s' "${GH_ISSUES:-[]}" | "$JQ" -r "$2"
    ;;
  "issue create") [ -z "${GH_CREATE_FAILS:-}" ] || exit 1 ;;
  "issue comment") [ -z "${GH_COMMENT_FAILS:-}" ] || exit 1 ;;
esac
"""

MYSQL_TITLE = "Python-Integration test-mysql is failing on master"
MYSQL_ISSUE = json.dumps([{"number": 7, "title": MYSQL_TITLE}])
# What a title search also returns: titles that contain the one looked for.
SIMILAR_ISSUES = [
    {"number": 8, "title": f"{MYSQL_TITLE} (3.12)"},
    {"number": 9, "title": f"[flaky] {MYSQL_TITLE}"},
]


def test_report_job_runs_on_master_pushes_upstream_with_issue_access_only() -> None:
    """The job that files issues runs for master pushes in apache/superset,
    whatever the other leg's result, and its token can only write issues."""
    job = _workflow("superset-python-integrationtest.yml")["jobs"][REPORT_JOB]
    for term in (
        "always()",
        "github.event_name == 'push'",
        "github.ref == 'refs/heads/master'",
        "github.repository == 'apache/superset'",
        "needs.test-mysql.result == 'failure'",
        "needs.test-sqlite.result == 'failure'",
    ):
        assert term in job["if"]
    condition = " ".join(job["if"].split())
    assert (
        "(needs.test-mysql.result == 'failure' || "
        "needs.test-sqlite.result == 'failure')"
    ) in condition
    # `changes` is there for its `last-evaluated-sha` output only.
    assert job["needs"] == ["changes", "test-mysql", "test-sqlite"]
    assert job["permissions"] == {"issues": "write"}
    assert job["timeout-minutes"] <= 10


def test_report_job_gets_the_last_covered_commit_from_the_changes_job() -> None:
    """The start of the issue's commit range travels from the detector step,
    through the `changes` job's outputs, to the script's environment; the
    script itself has no `${{ }}` expressions."""
    # pylint: disable=import-outside-toplevel
    import yaml

    action = yaml.safe_load(
        (
            _workflow_path("superset-python-integrationtest.yml").parents[1]
            / "actions/change-detector/action.yml"
        ).read_text(encoding="utf-8")
    )
    assert action["outputs"]["last-evaluated-sha"]["value"] == (
        "${{ steps.change-detector.outputs.last-evaluated-sha }}"
    )

    jobs = _workflow("superset-python-integrationtest.yml")["jobs"]
    assert jobs["changes"]["outputs"]["last-evaluated-sha"] == (
        "${{ steps.check.outputs.last-evaluated-sha }}"
    )
    (step,) = jobs[REPORT_JOB]["steps"]
    assert step["env"]["LAST_COVERED"] == (
        "${{ needs.changes.outputs.last-evaluated-sha }}"
    )
    assert "${{" not in step["run"]


def _run_report_script(tmp_path: Path, **env: str) -> tuple[int, list[str]]:
    """Runs the report step's script against the stand-in `gh` and returns its
    exit code and the `gh` calls it made."""
    jq = shutil.which("jq") or ""
    if not jq:
        pytest.skip("the stand-in gh needs jq")
    job = _workflow("superset-python-integrationtest.yml")["jobs"][REPORT_JOB]
    (script,) = [step["run"] for step in job["steps"]]
    stub = tmp_path / "gh"
    stub.write_text(GH_STUB)
    stub.chmod(0o755)
    log = tmp_path / "gh.log"
    log.touch()
    result = subprocess.run(  # noqa: S603
        ["bash", "-e", "-c", script],  # noqa: S607
        env={
            "PATH": f"{tmp_path}:/usr/bin:/bin",
            "GH_LOG": str(log),
            "JQ": jq,
            "REPOSITORY": "apache/superset",
            "RUN_URL": "https://github.com/apache/superset/actions/runs/1",
            "COMPARE_URL": "https://github.com/apache/superset/compare",
            "BEFORE": "a" * 40,
            "LAST_COVERED": "c" * 40,
            "SHA": "b" * 40,
            **env,
        },
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode, log.read_text().splitlines()


@pytest.mark.parametrize(
    "mysql,sqlite,stub_env,expected_calls,returncode",
    [
        ("failure", "success", {}, ["list test-mysql", "create test-mysql"], 0),
        ("cancelled", "failure", {}, ["list test-sqlite", "create test-sqlite"], 0),
        ("failure", "skipped", {}, ["list test-mysql", "create test-mysql"], 0),
        (
            "failure",
            "failure",
            {},
            [
                "list test-mysql",
                "create test-mysql",
                "list test-sqlite",
                "create test-sqlite",
            ],
            0,
        ),
        (
            "failure",
            "failure",
            {"GH_ISSUES": MYSQL_ISSUE},
            ["list test-mysql", "comment 7", "list test-sqlite", "create test-sqlite"],
            0,
        ),
        # The lookup returns issues whose titles only contain the one looked
        # for: none of them is commented on, and the issue is opened.
        (
            "failure",
            "success",
            {"GH_ISSUES": json.dumps(SIMILAR_ISSUES)},
            ["list test-mysql", "create test-mysql"],
            0,
        ),
        # With the exact title among them, that issue gets the comment.
        (
            "failure",
            "success",
            {
                "GH_ISSUES": json.dumps(
                    [SIMILAR_ISSUES[0], *json.loads(MYSQL_ISSUE), SIMILAR_ISSUES[1]]
                )
            },
            ["list test-mysql", "comment 7"],
            0,
        ),
        # A failed lookup opens nothing and fails the job; the other backend
        # is still looked up.
        (
            "failure",
            "failure",
            {"GH_LIST_FAILS": "1"},
            ["list test-mysql", "list test-sqlite"],
            1,
        ),
        # A failed `issue create` fails the job; the other backend is still
        # reported.
        (
            "failure",
            "failure",
            {"GH_CREATE_FAILS": "1"},
            [
                "list test-mysql",
                "create test-mysql",
                "list test-sqlite",
                "create test-sqlite",
            ],
            1,
        ),
        # So does a failed `issue comment`.
        (
            "failure",
            "failure",
            {"GH_ISSUES": MYSQL_ISSUE, "GH_COMMENT_FAILS": "1"},
            ["list test-mysql", "comment 7", "list test-sqlite", "create test-sqlite"],
            1,
        ),
        ("cancelled", "skipped", {}, [], 0),
    ],
)
def test_report_job_script(
    tmp_path: Path,
    mysql: str,
    sqlite: str,
    stub_env: dict[str, str],
    expected_calls: list[str],
    returncode: int,
) -> None:
    """One issue per failed backend, a comment when its issue is open, and
    nothing for any other result."""
    code, calls = _run_report_script(
        tmp_path, MYSQL_RESULT=mysql, SQLITE_RESULT=sqlite, **stub_env
    )

    assert code == returncode
    assert len(calls) == len(expected_calls), calls
    for call, expected in zip(calls, expected_calls, strict=True):
        verb, target = expected.split()
        if verb == "comment":
            assert call.startswith(f"issue comment {target} ")
        else:
            assert call.startswith(f"issue {verb} ")
            assert f"Python-Integration {target} is failing on master" in call
        if verb != "list":
            assert "actions/runs/1" in call
            # The range starts at the last covered commit, not the push's
            # own `before`.
            assert f"compare/{'c' * 40}...{'b' * 40} " in call
            assert f"`{'c' * 40}..{'b' * 40}`" in call
            assert "a" * 40 not in call
        if verb == "create":
            assert "--label python " in call


def test_report_job_script_names_the_commit_when_the_push_has_no_before(
    tmp_path: Path,
) -> None:
    code, calls = _run_report_script(
        tmp_path,
        MYSQL_RESULT="failure",
        SQLITE_RESULT="success",
        BEFORE="0" * 40,
        LAST_COVERED="",
    )
    assert code == 0
    assert f"Commit: {'b' * 40}" in calls[-1]
    assert "0000" not in calls[-1]


@pytest.mark.parametrize("last_covered", ["", "all", "c" * 39, f"{'c' * 40};x"])
def test_report_job_script_links_the_newest_push_without_a_last_covered_commit(
    tmp_path: Path, last_covered: str
) -> None:
    """Without a full commit id to start from, the issue links the newest push
    and says the run may cover more."""
    code, calls = _run_report_script(
        tmp_path,
        MYSQL_RESULT="failure",
        SQLITE_RESULT="success",
        LAST_COVERED=last_covered,
    )
    assert code == 0
    assert (
        f"Newest push: https://github.com/apache/superset/compare/{'a' * 40}"
        in (calls[-1])
    )
    assert f"`{'a' * 40}..{'b' * 40}`" in calls[-1]
    assert "may include earlier pushes" in calls[-1]
    assert "ccc" not in calls[-1]


def test_detect_languages_classifies_js_outside_frontend_dir() -> None:
    """A .js file outside superset-frontend/ is still "javascript", even
    though PATTERNS groups it under "python" by directory -- the gap
    https://github.com/apache/superset/issues/44822 tracks."""
    files = ["superset/mcp_service/index.js"]
    assert change_detector.detect_languages(files) == ["javascript"]
    assert change_detector.detect_changes(files, change_detector.PATTERNS["python"])
    assert not change_detector.detect_changes(
        files, change_detector.PATTERNS["frontend"]
    )


def test_detect_languages_mixed_py_and_ts() -> None:
    files = ["superset/foo.py", "superset-frontend/src/bar.tsx"]
    assert change_detector.detect_languages(files) == ["javascript", "python"]


def test_detect_languages_ignores_unmapped_extensions() -> None:
    assert change_detector.detect_languages(["docs/intro.md", "Dockerfile"]) == []


def test_detect_languages_none_means_every_language() -> None:
    """workflow_dispatch/schedule runs assume everything changed."""
    assert change_detector.detect_languages(None) == ["javascript", "python"]


def test_group_language_extensions_reuses_pattern_group_names() -> None:
    """The language map is keyed by the same group names as PATTERNS,
    rather than introducing its own, so a group's language(s) can be looked
    up directly."""
    assert set(change_detector.GROUP_LANGUAGE_EXTENSIONS) <= set(
        change_detector.PATTERNS
    )
    assert change_detector.GROUP_LANGUAGE_EXTENSIONS["python"] == {".py": "python"}
    assert change_detector.GROUP_LANGUAGE_EXTENSIONS["frontend"][".tsx"] == (
        "javascript"
    )


def test_main_writes_languages_to_github_output(tmp_path, monkeypatch) -> None:
    """`main()` must write `languages` to $GITHUB_OUTPUT, not just compute it
    -- a value that's assigned but never written is invisible to any
    consuming workflow step."""
    output_file = tmp_path / "github_output.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output_file))
    monkeypatch.setattr(
        change_detector,
        "fetch_changed_files_push",
        lambda repo, sha, before_sha=None: [
            "superset/foo.py",
            "superset-frontend/src/bar.tsx",
        ],
    )

    change_detector.main("push", "deadbeef", "apache/superset")

    output = output_file.read_text()
    assert 'languages=["javascript", "python"]' in output
    assert "python=true" in output
    assert "frontend=true" in output


def test_main_languages_respects_the_99_file_cap(tmp_path, monkeypatch) -> None:
    """A push/PR touching >= 99 files is treated as "everything changed" for
    the PATTERNS groups; languages must honor the same cap so a consumer
    combining both outputs never sees a language silently excluded by it."""
    output_file = tmp_path / "github_output.txt"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output_file))
    monkeypatch.setattr(
        change_detector,
        "fetch_changed_files_push",
        lambda repo, sha, before_sha=None: [f"docs/page{i}.md" for i in range(99)],
    )

    change_detector.main("push", "deadbeef", "apache/superset")

    output = output_file.read_text()
    assert 'languages=["javascript", "python"]' in output


@pytest.mark.parametrize("group", ["frontend", "python"])
def test_composite_action_changes_trigger_tests(group: str) -> None:
    """Composite actions are shared setup matched by nothing else, so a change
    to one can break a job while touching neither superset-frontend/ nor
    superset/. setup-backend is a backend action, so "python" needs it too."""
    assert change_detector.detect_changes(
        [".github/actions/setup-backend/action.yml"],
        change_detector.PATTERNS[group],
    )


@pytest.mark.parametrize(
    "path",
    [
        "superset-core/src/superset_core/semantic_layers/layer.py",
        "superset-core/tests/semantic_layers/test_registration.py",
        "superset-core/pyproject.toml",
    ],
)
def test_sdk_changes_trigger_python_unit_workflow(path: str) -> None:
    """SDK-only changes must run the workflow that contains the SDK test step."""
    assert change_detector.detect_changes([path], change_detector.PATTERNS["python"])


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("superset/tasks/async_queries.py", True),
        ("superset/tasks/api.py", True),
        ("superset/commands/tasks/cancel.py", True),
        ("superset/daos/tasks.py", True),
        ("superset/models/tasks.py", True),
        ("superset/coordination/cache_backend.py", True),
        ("superset-core/src/superset_core/tasks/types.py", True),
        ("tests/integration_tests/superset_test_config.py", True),
        ("tests/integration_tests/superset_test_config_gaq.py", True),
        ("superset-frontend/src/hooks/useTabId.ts", True),
        (
            "superset-frontend/src/dashboard/components/nativeFilters/"
            "FilterBar/FilterControls/FilterValue.tsx",
            True,
        ),
        ("superset-frontend/src/SqlLab/actions/sqlLab.ts", True),
        ("superset-frontend/src/middleware/asyncEvent.ts", True),
        (
            "superset-frontend/playwright/tests/dashboard/global-async-query.spec.ts",
            True,
        ),
        ("superset-frontend/src/components/Chart/chartAction.ts", True),
        ("superset-frontend/src/utils/asyncMode.ts", True),
        ("superset/realtime/publish.py", True),
        ("superset/common/query_context_processor.py", True),
        ("superset/common/query_serialization.py", True),
        ("superset/sql_lab.py", True),
        ("superset/commands/sql_lab/execute.py", True),
        ("superset/commands/distributed_lock/acquire.py", True),
        ("superset/distributed_lock/utils.py", True),
        ("superset/models/task_subscribers.py", True),
        ("superset/models/task_dependencies.py", True),
        ("superset/utils/cache_manager.py", True),
        ("superset/charts/data/api.py", True),
        (
            "superset-frontend/packages/superset-ui-core/src/connection/SupersetClientClass.ts",
            True,
        ),
        (".github/workflows/superset-e2e.yml", True),
        ("superset-frontend/playwright/pages/DashboardPage.ts", True),
        ("superset-frontend/playwright/components/core/Modal.ts", True),
        ("superset-frontend/playwright/helpers/fixtures/testAssets.ts", True),
        (
            "superset-frontend/playwright/tests/dashboard/dashboard-test-helpers.ts",
            True,
        ),
        ("superset/charts/schemas.py", True),
        ("superset/commands/chart/data/get_data_command.py", True),
        ("superset-frontend/src/explore/exploreUtils/index.ts", True),
        ("superset-frontend/playwright/tests/explore/chart.spec.ts", False),
        ("superset/app.py", False),
        ("superset-frontend/src/dashboard/components/Header/index.tsx", False),
        ("superset/mcp_service/chart/tool/get_chart_info.py", False),
        # The suite runs with WEBSOCKET_ENABLE off, so the websocket server
        # alone never changes its outcome.
        ("superset-websocket/src/index.ts", False),
    ],
)
def test_e2e_async_queries_group(path: str, expected: bool) -> None:
    """On pull requests, E2E runs its GAQ suite only for the paths it guards;
    everything else waits for the master push."""
    assert (
        change_detector.detect_changes(
            [path], change_detector.PATTERNS["e2e-async-queries"]
        )
        is expected
    )


RUNS_URL = (
    "https://api.github.com/repos/apache/superset/actions/workflows/"
    "superset-e2e.yml/runs?branch=master&event=push&per_page=100"
)


def _run_env(monkeypatch: pytest.MonkeyPatch, run_id: str = "500") -> None:
    monkeypatch.setenv(
        "GITHUB_WORKFLOW_REF",
        "apache/superset/.github/workflows/superset-e2e.yml@refs/heads/master",
    )
    monkeypatch.setenv("GITHUB_REF_NAME", "master")
    monkeypatch.setenv("GITHUB_RUN_ID", run_id)


def test_last_evaluated_sha_skips_cancelled_and_newer_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Runs replaced in the queue are cancelled, so the diff starts at the last
    run that actually ran, covering every replaced push."""
    _run_env(monkeypatch)
    runs = {
        "workflow_runs": [
            {"id": 501, "head_sha": "newer", "conclusion": None},
            {"id": 500, "head_sha": "this", "conclusion": None},
            {"id": 499, "head_sha": "replaced-2", "conclusion": "cancelled"},
            {"id": 498, "head_sha": "replaced-1", "conclusion": "cancelled"},
            {"id": 497, "head_sha": "ran", "conclusion": "failure"},
            {"id": 496, "head_sha": "older", "conclusion": "success"},
        ]
    }
    with mock.patch.object(
        change_detector, "fetch_files_github_api", return_value=runs
    ) as api_mock:
        base = change_detector.last_evaluated_sha("apache/superset", "this", "prev")

    api_mock.assert_called_once_with(RUNS_URL)
    assert base == "ran"


def test_last_evaluated_sha_skip_failed_passes_over_failed_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failed build published nothing, so the diff starts at the last run
    that succeeded."""
    _run_env(monkeypatch)
    runs = {
        "workflow_runs": [
            {"id": 499, "head_sha": "failed", "conclusion": "failure"},
            {"id": 498, "head_sha": "replaced", "conclusion": "cancelled"},
            {"id": 497, "head_sha": "timed-out", "conclusion": "timed_out"},
            {"id": 496, "head_sha": "built", "conclusion": "success"},
        ]
    }
    with mock.patch.object(
        change_detector, "fetch_files_github_api", return_value=runs
    ):
        base = change_detector.last_evaluated_sha(
            "apache/superset", "this", "prev", skip_failed=True
        )

    assert base == "built"


def test_last_evaluated_sha_skip_failed_passes_over_a_queued_rerun(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A re-run of a failed build keeps its run id and has no conclusion while
    it waits behind this run, so it has published nothing yet: the diff starts
    at the last run that succeeded, not at the re-run's head."""
    _run_env(monkeypatch)
    runs = {
        "workflow_runs": [
            {"id": 499, "head_sha": "rerun-of-failed", "conclusion": None},
            {"id": 498, "head_sha": "built", "conclusion": "success"},
        ]
    }
    with mock.patch.object(
        change_detector, "fetch_files_github_api", return_value=runs
    ):
        base = change_detector.last_evaluated_sha(
            "apache/superset", "this", "prev", skip_failed=True
        )

    assert base == "built"


SUPERSEDED_STEP = "Superseded by a newer commit"


def _jobs(*step_conclusions: tuple[str, str]) -> dict[str, Any]:
    return {
        "jobs": [
            {
                "name": "docker-build (lean)",
                "steps": [
                    {"name": name, "conclusion": conclusion}
                    for name, conclusion in step_conclusions
                ],
            }
        ]
    }


def test_last_evaluated_sha_superseded_step_passes_over_a_superseded_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A run that skipped its build because a newer commit reached the branch
    succeeds without building anything, so the diff starts at the run before
    it: a code push followed closely by a docs-only push still gets built."""
    _run_env(monkeypatch)
    runs = {
        "workflow_runs": [
            {
                "id": 499,
                "head_sha": "superseded-code-push",
                "conclusion": "success",
                "jobs_url": "https://api/runs/499/jobs",
            },
            {
                "id": 498,
                "head_sha": "built",
                "conclusion": "success",
                "jobs_url": "https://api/runs/498/jobs",
            },
        ]
    }
    responses = {
        RUNS_URL: runs,
        "https://api/runs/499/jobs?filter=latest&per_page=100": _jobs(
            ("Checkout", "success"), (SUPERSEDED_STEP, "success")
        ),
        "https://api/runs/498/jobs?filter=latest&per_page=100": _jobs(
            ("Checkout", "success"), (SUPERSEDED_STEP, "skipped")
        ),
    }
    with mock.patch.object(
        change_detector, "fetch_files_github_api", side_effect=responses.__getitem__
    ):
        base = change_detector.last_evaluated_sha(
            "apache/superset",
            "this",
            "prev",
            skip_failed=True,
            superseded_step=SUPERSEDED_STEP,
        )

    assert base == "built"


def test_last_evaluated_sha_superseded_step_skips_cancelled_runs_unread(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A superseded run that cancelled itself is passed over on its
    conclusion alone, without reading its jobs."""
    _run_env(monkeypatch)
    runs = {
        "workflow_runs": [
            {
                "id": 499,
                "head_sha": "superseded-code-push",
                "conclusion": "cancelled",
                "jobs_url": "https://api/runs/499/jobs",
            },
            {
                "id": 498,
                "head_sha": "built",
                "conclusion": "success",
                "jobs_url": "https://api/runs/498/jobs",
            },
        ]
    }
    responses = {
        RUNS_URL: runs,
        "https://api/runs/498/jobs?filter=latest&per_page=100": _jobs(
            ("Checkout", "success"), (SUPERSEDED_STEP, "skipped")
        ),
    }
    with mock.patch.object(
        change_detector, "fetch_files_github_api", side_effect=responses.__getitem__
    ) as api_mock:
        base = change_detector.last_evaluated_sha(
            "apache/superset",
            "this",
            "prev",
            skip_failed=True,
            superseded_step=SUPERSEDED_STEP,
        )

    # A request for run 499's jobs would raise KeyError in the mock, which
    # _ran_step treats as an unreadable job list, so the base alone can't
    # show the run was left unread.
    assert api_mock.call_args_list == [
        mock.call(RUNS_URL),
        mock.call("https://api/runs/498/jobs?filter=latest&per_page=100"),
    ]
    assert base == "built"


@pytest.mark.parametrize(
    "error",
    [
        URLError("boom"),
        TimeoutError("The read operation timed out"),
    ],
)
def test_last_evaluated_sha_superseded_step_passes_over_unreadable_jobs(
    monkeypatch: pytest.MonkeyPatch, error: Exception
) -> None:
    """When a run's jobs can't be read, it's passed over: at worst the next
    run rebuilds changes that were already built."""
    _run_env(monkeypatch)
    runs = {
        "workflow_runs": [
            {
                "id": 499,
                "head_sha": "unknown",
                "conclusion": "success",
                "jobs_url": "https://api/runs/499/jobs",
            },
            {
                "id": 498,
                "head_sha": "built",
                "conclusion": "success",
                "jobs_url": "https://api/runs/498/jobs",
            },
        ]
    }

    def fake_api(url: str) -> dict[str, Any]:
        if url == RUNS_URL:
            return runs
        if url.startswith("https://api/runs/499/"):
            raise error
        return _jobs((SUPERSEDED_STEP, "skipped"))

    with mock.patch.object(
        change_detector, "fetch_files_github_api", side_effect=fake_api
    ):
        base = change_detector.last_evaluated_sha(
            "apache/superset",
            "this",
            "prev",
            skip_failed=True,
            superseded_step=SUPERSEDED_STEP,
        )

    assert base == "built"


def test_ran_step_counts_a_run_whose_jobs_keep_timing_out() -> None:
    """A read timeout that outlasts the retries leaves the job list unread,
    so the run is passed over like any other unreadable one."""
    with (
        mock.patch.object(
            change_detector,
            "urlopen",
            side_effect=lambda *args, **kwargs: _read_timeout_response(),
        ) as urlopen_mock,
        mock.patch.object(change_detector.time, "sleep"),
    ):
        ran = change_detector._ran_step(
            {"id": 499, "jobs_url": "https://api/runs/499/jobs"}, SUPERSEDED_STEP
        )

    assert ran is True
    assert urlopen_mock.call_count == change_detector.MAX_RETRIES


def test_last_evaluated_sha_without_superseded_step_reads_no_jobs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Workflows that don't pass superseded_step make no extra API calls."""
    _run_env(monkeypatch)
    runs = {
        "workflow_runs": [
            {"id": 499, "head_sha": "built", "conclusion": "success"},
        ]
    }
    with mock.patch.object(
        change_detector, "fetch_files_github_api", return_value=runs
    ) as api_mock:
        base = change_detector.last_evaluated_sha(
            "apache/superset", "this", "prev", skip_failed=True
        )

    api_mock.assert_called_once_with(RUNS_URL)
    assert base == "built"


def test_main_push_skip_failed_runs_rebuilds_after_a_failed_code_push(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A docs-only push after a code push whose build failed still diffs from
    the last successful run, so the code change is built."""
    _run_env(monkeypatch)
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "github-output"))
    monkeypatch.setenv("CHANGE_DETECTOR_SINCE_LAST_RUN", "true")
    monkeypatch.setenv("CHANGE_DETECTOR_SKIP_FAILED_RUNS", "true")
    monkeypatch.setattr(change_detector, "get_push_event", lambda: {"before": "failed"})
    runs = {
        "workflow_runs": [
            {"id": 499, "head_sha": "failed", "conclusion": "failure"},
            {"id": 498, "head_sha": "built", "conclusion": "success"},
        ]
    }
    monkeypatch.setattr(change_detector, "fetch_files_github_api", lambda url: runs)
    diff_mock = mock.MagicMock(return_value=["docs/README.md", "superset/app.py"])
    monkeypatch.setattr(change_detector, "changed_files_push", diff_mock)

    assert change_detector.push_changed_files("apache/superset", "this") == [
        "docs/README.md",
        "superset/app.py",
    ]
    diff_mock.assert_called_once_with("apache/superset", "this", "built")


def test_last_evaluated_sha_counts_an_in_progress_run(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _run_env(monkeypatch)
    runs = {
        "workflow_runs": [
            {"id": 499, "head_sha": "running", "conclusion": None},
            {"id": 498, "head_sha": "older", "conclusion": "success"},
        ]
    }
    with mock.patch.object(
        change_detector, "fetch_files_github_api", return_value=runs
    ):
        assert (
            change_detector.last_evaluated_sha("apache/superset", "this", "prev")
            == "running"
        )


@pytest.mark.parametrize(
    "result",
    [
        HTTPError("http://api", 403, "Forbidden", {}, None),  # type: ignore
        TimeoutError("The read operation timed out"),
        {"message": "Not Found"},
    ],
)
def test_last_evaluated_sha_checks_everything_when_runs_api_fails(
    monkeypatch: pytest.MonkeyPatch, result: object
) -> None:
    """Without the run list, a replaced push could be skipped for good, so the
    run checks everything rather than diffing from `before`."""
    _run_env(monkeypatch)
    api_mock = mock.MagicMock()
    if isinstance(result, Exception):
        api_mock.side_effect = result
    else:
        api_mock.return_value = result
    monkeypatch.setattr(change_detector, "fetch_files_github_api", api_mock)

    assert (
        change_detector.last_evaluated_sha("apache/superset", "this", "prev")
        == change_detector.EVALUATE_ALL
    )


@pytest.mark.parametrize(
    "result",
    [
        {"workflow_runs": []},
        # Only this run and newer ones: there is nothing earlier to cover.
        {"workflow_runs": [{"id": 501, "head_sha": "x", "conclusion": None}]},
    ],
)
def test_last_evaluated_sha_falls_back_to_before(
    monkeypatch: pytest.MonkeyPatch, result: object
) -> None:
    _run_env(monkeypatch)
    api_mock = mock.MagicMock()
    if isinstance(result, Exception):
        api_mock.side_effect = result
    else:
        api_mock.return_value = result
    monkeypatch.setattr(change_detector, "fetch_files_github_api", api_mock)

    assert change_detector.last_evaluated_sha("apache/superset", "this", "prev") == (
        "prev"
    )


def test_last_evaluated_sha_checks_everything_when_every_earlier_run_was_cancelled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A run that ran is out of reach, so diffing from `before` would skip the
    replaced pushes."""
    _run_env(monkeypatch)
    runs = {
        "workflow_runs": [
            {"id": 500, "head_sha": "this", "conclusion": None},
            *(
                {"id": 499 - i, "head_sha": f"replaced-{i}", "conclusion": "cancelled"}
                for i in range(99)
            ),
        ]
    }
    with mock.patch.object(
        change_detector, "fetch_files_github_api", return_value=runs
    ):
        assert (
            change_detector.last_evaluated_sha("apache/superset", "this", "prev")
            == change_detector.EVALUATE_ALL
        )


def test_last_evaluated_sha_needs_the_run_context(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for var in ("GITHUB_WORKFLOW_REF", "GITHUB_REF_NAME", "GITHUB_RUN_ID"):
        monkeypatch.delenv(var, raising=False)
    with mock.patch.object(change_detector, "fetch_files_github_api") as api_mock:
        assert change_detector.last_evaluated_sha("apache/superset", "a", "b") == "b"
    api_mock.assert_not_called()


def _push_main(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, responses: dict[str, object]
) -> str:
    event_file = tmp_path / "github-event.json"
    event_file.write_text(json.dumps({"before": "prev", "after": "this"}))
    output_file = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_file))
    monkeypatch.setenv("GITHUB_OUTPUT", str(output_file))
    with mock.patch.object(
        change_detector,
        "fetch_files_github_api",
        side_effect=lambda url: responses[url],
    ):
        change_detector.main("push", "this", "apache/superset")
    return output_file.read_text()


def test_main_push_since_last_run_covers_a_replaced_python_push(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The surviving push only touches the frontend; the replaced one touched
    Python, so python must still be detected."""
    _run_env(monkeypatch)
    monkeypatch.setenv("CHANGE_DETECTOR_SINCE_LAST_RUN", "true")
    output = _push_main(
        tmp_path,
        monkeypatch,
        {
            RUNS_URL: {
                "workflow_runs": [
                    {"id": 499, "head_sha": "prev", "conclusion": "cancelled"},
                    {"id": 498, "head_sha": "ran", "conclusion": "success"},
                ]
            },
            "https://api.github.com/repos/apache/superset/compare/ran...this": {
                "files": [
                    {"filename": "superset/foo.py"},
                    {"filename": "superset-frontend/src/foo.tsx"},
                ]
            },
        },
    )
    assert "python=true" in output
    assert "frontend=true" in output
    assert "last-evaluated-sha=ran" in output.splitlines()


def test_main_push_passes_over_a_superseded_run_named_in_the_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run for the previous push succeeded without building, so a
    docs-only push must diff from the last run that built and pick up the
    code change in between. The step name reaches the detector through the
    environment, as the composite action passes it."""
    _run_env(monkeypatch)
    monkeypatch.setenv("CHANGE_DETECTOR_SINCE_LAST_RUN", "true")
    monkeypatch.setenv("CHANGE_DETECTOR_SKIP_FAILED_RUNS", "true")
    monkeypatch.setenv("CHANGE_DETECTOR_SUPERSEDED_STEP", SUPERSEDED_STEP)
    output = _push_main(
        tmp_path,
        monkeypatch,
        {
            RUNS_URL: {
                "workflow_runs": [
                    {
                        "id": 499,
                        "head_sha": "prev",
                        "conclusion": "success",
                        "jobs_url": "https://api/runs/499/jobs",
                    },
                    {
                        "id": 498,
                        "head_sha": "built",
                        "conclusion": "success",
                        "jobs_url": "https://api/runs/498/jobs",
                    },
                ]
            },
            "https://api/runs/499/jobs?filter=latest&per_page=100": _jobs(
                ("Checkout", "success"), (SUPERSEDED_STEP, "success")
            ),
            "https://api/runs/498/jobs?filter=latest&per_page=100": _jobs(
                ("Checkout", "success"), (SUPERSEDED_STEP, "skipped")
            ),
            "https://api.github.com/repos/apache/superset/compare/built...this": {
                "files": [
                    {"filename": "superset/foo.py"},
                    {"filename": "docs/docs/intro.md"},
                ]
            },
            # The range the detector uses when the step name doesn't arrive:
            # the docs-only push alone.
            "https://api.github.com/repos/apache/superset/compare/prev...this": {
                "files": [{"filename": "docs/docs/intro.md"}]
            },
        },
    )
    assert "python=true" in output


def test_main_push_without_since_last_run_keeps_the_push_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run_env(monkeypatch)
    monkeypatch.delenv("CHANGE_DETECTOR_SINCE_LAST_RUN", raising=False)
    output = _push_main(
        tmp_path,
        monkeypatch,
        {
            "https://api.github.com/repos/apache/superset/compare/prev...this": {
                "files": [{"filename": "superset-frontend/src/foo.tsx"}]
            },
        },
    )
    assert "python=true" not in output
    assert "frontend=true" in output
    assert "last-evaluated-sha" not in output


def test_main_push_since_last_run_assumes_all_changed_without_a_covering_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Every earlier run was cancelled, so every group runs, even though this
    push only touches the frontend."""
    _run_env(monkeypatch)
    monkeypatch.setenv("CHANGE_DETECTOR_SINCE_LAST_RUN", "true")
    output = _push_main(
        tmp_path,
        monkeypatch,
        {
            RUNS_URL: {
                "workflow_runs": [
                    {"id": 499, "head_sha": "prev", "conclusion": "cancelled"},
                    {"id": 498, "head_sha": "older", "conclusion": "cancelled"},
                ]
            },
        },
    )
    for group in change_detector.PATTERNS:
        assert f"{group}=true" in output
    assert "last-evaluated-sha" not in output


def test_main_push_since_last_run_writes_before_when_the_last_run_covered_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run_env(monkeypatch)
    monkeypatch.setenv("CHANGE_DETECTOR_SINCE_LAST_RUN", "true")
    output = _push_main(
        tmp_path,
        monkeypatch,
        {
            RUNS_URL: {
                "workflow_runs": [
                    {"id": 499, "head_sha": "prev", "conclusion": "failure"},
                ]
            },
            "https://api.github.com/repos/apache/superset/compare/prev...this": {
                "files": [{"filename": "superset/foo.py"}]
            },
        },
    )
    assert "last-evaluated-sha=prev" in output.splitlines()


def test_main_push_since_last_run_writes_no_base_for_a_forced_push(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A forced push runs every group, so there is no base to report even when
    an earlier run covered a commit."""
    _run_env(monkeypatch)
    monkeypatch.setenv("CHANGE_DETECTOR_SINCE_LAST_RUN", "true")
    event_file = tmp_path / "github-event.json"
    event_file.write_text(json.dumps({"before": "prev", "forced": True}))
    output_file = tmp_path / "github-output"
    monkeypatch.setenv("GITHUB_EVENT_PATH", str(event_file))
    monkeypatch.setenv("GITHUB_OUTPUT", str(output_file))
    runs = {"workflow_runs": [{"id": 498, "head_sha": "ran", "conclusion": "success"}]}
    with mock.patch.object(
        change_detector, "fetch_files_github_api", return_value=runs
    ):
        change_detector.main("push", "this", "apache/superset")
    output = output_file.read_text()
    for group in change_detector.PATTERNS:
        assert f"{group}=true" in output
    assert "last-evaluated-sha" not in output


APP_ROOT_CASES = [
    (".github/workflows/bashlib.sh", True),
    (".github/actions/change-detector/action.yml", True),
    ("scripts/change_detector.py", True),
    ("requirements/base.txt", True),
    ("pyproject.toml", True),
    ("superset/app.py", True),
    ("superset/config.py", True),
    ("superset/initialization/__init__.py", True),
    ("superset/middleware/legacy_prefix_redirect.py", True),
    ("superset/templates/superset/spa.html", True),
    ("superset/extensions/__init__.py", True),
    ("superset/utils/urls.py", True),
    ("superset/views/base.py", True),
    ("superset/views/pwa_manifest.py", True),
    ("superset-frontend/package.json", True),
    ("superset-frontend/package-lock.json", True),
    ("superset-frontend/webpack.config.js", True),
    ("superset-frontend/playwright.config.ts", True),
    ("superset-frontend/src/preamble.ts", True),
    ("superset-frontend/src/setup/setupClient.ts", True),
    ("superset-frontend/src/views/routes.tsx", True),
    ("superset-frontend/src/embedded/index.tsx", True),
    ("superset-frontend/src/pages/Login/index.tsx", True),
    ("superset-frontend/src/utils/navigationUtils.ts", True),
    ("superset-frontend/src/utils/pathUtils.ts", True),
    ("superset-frontend/src/utils/getBootstrapData.ts", True),
    (
        "superset-frontend/packages/superset-ui-core/src/connection/SupersetClientClass.ts",
        True,
    ),
    (".github/workflows/superset-e2e.yml", True),
    ("superset-frontend/playwright/pages/DashboardPage.ts", True),
    ("superset-frontend/playwright/components/core/Modal.ts", True),
    ("superset-frontend/playwright/tests/explore/chart.spec.ts", True),
    ("superset-frontend/src/explore/exploreUtils/index.ts", True),
    ("tests/integration_tests/superset_test_config.py", True),
    ("superset-frontend/src/SqlLab/components/ResultSet/index.tsx", True),
    ("superset/tasks/async_queries.py", False),
    ("superset/extensions/metastore_cache.py", False),
    ("superset-frontend/src/dashboard/components/Header/index.tsx", False),
    ("superset/mcp_service/chart/tool/get_chart_info.py", False),
]


@pytest.mark.parametrize(("path", "expected"), APP_ROOT_CASES)
def test_e2e_app_root_group(path: str, expected: bool) -> None:
    """On pull requests, E2E runs its `/app/prefix` leg only for the paths it
    guards; everything else waits for the master push."""
    assert (
        change_detector.detect_changes([path], change_detector.PATTERNS["e2e-app-root"])
        is expected
    )


def test_e2e_app_root_group_patterns_each_have_a_case() -> None:
    """A deleted or mistyped pattern fails here instead of leaving the group
    test green."""
    for pattern in change_detector.PATTERNS["e2e-app-root"]:
        assert any(
            expected and re.match(pattern, path) for path, expected in APP_ROOT_CASES
        ), pattern


def _groups_for(path: str) -> set[str]:
    return {
        group
        for group, patterns in change_detector.PATTERNS.items()
        if change_detector.detect_changes([path], patterns)
    }


@pytest.mark.parametrize(
    "path",
    [
        "superset/translations/es/LC_MESSAGES/messages.po",
        "superset/translations/pt_BR/LC_MESSAGES/messages.po",
        "superset/translations/messages.pot",
        "superset/translations/de/LC_MESSAGES/messages.mo",
    ],
)
def test_catalog_only_change_runs_translations_but_no_app_suites(path: str) -> None:
    """A catalog-only change runs the Translations checks (babel-extract and
    the language-pack build) and nothing gated on "python" or "python-app"."""
    groups = _groups_for(path)
    assert "translations" in groups
    assert "python" not in groups
    assert "python-app" not in groups


@pytest.mark.parametrize(
    "path",
    [
        "superset/translations/utils.py",
        "superset/translations/__init__.py",
        "superset/translations/babel.cfg",
        "superset/translations/do-not-translate.txt",
        "superset/translations/empty_language_pack.json",
        "superset/translations/requirements.txt",
        "superset/views/core.py",
    ],
)
def test_non_catalog_superset_files_still_run_python(path: str) -> None:
    groups = _groups_for(path)
    assert {"python", "python-app"} <= groups


@pytest.mark.parametrize(
    "path",
    [
        "scripts/translations/babel_update.sh",
        ".github/workflows/superset-translations.yml",
    ],
)
def test_translation_tooling_runs_translations(path: str) -> None:
    assert "translations" in _groups_for(path)


@pytest.mark.parametrize(
    "path",
    [
        "tests/unit_tests/sql/parse_tests.py",
        "tests/unit_tests/conftest.py",
        "tests/unit_tests/translations/sk_czech_letters_test.py",
    ],
)
def test_unit_test_only_change_skips_app_suites(path: str) -> None:
    """Python-Unit runs unit tests; Integration, E2E and App CLI don't."""
    groups = _groups_for(path)
    assert "python" in groups
    assert "python-app" not in groups


@pytest.mark.parametrize(
    "path",
    [
        "tests/integration_tests/charts/api_tests.py",
        "tests/integration_tests/superset_test_config.py",
        "tests/conftest.py",
        "tests/common/query_context_generator.py",
        "tests/fixtures/birth_names.py",
        "tests/example_data/data_loading/base_data_loader.py",
        "tests/e2e_extensions/README.md",
        "tests/unit_tests/fixtures/common.py",
        "tests/unit_tests/annotation_layers/fixtures.py",
        "tests/unit_tests/commands/report/execution_claim_test.py",
        "tests/unit_tests/semantic_layers/conftest.py",
        "tests/unit_tests/__init__.py",
    ],
)
def test_shared_test_support_runs_app_suites(path: str) -> None:
    groups = _groups_for(path)
    assert {"python", "python-app"} <= groups


def test_python_app_is_python_without_unit_tests_or_catalogs() -> None:
    """Anything outside tests/unit_tests/ that sets "python" sets "python-app"
    too, so the app suites never miss a change Python-Unit would see."""
    for path in [
        "superset-core/src/superset_core/api.py",
        "scripts/python_tests.sh",
        "requirements/base.txt",
        "pyproject.toml",
        "setup.py",
        ".github/actions/setup-backend/action.yml",
        ".github/workflows/superset-python-integrationtest.yml",
        "docker-compose-image-tag.yml",
    ]:
        assert {"python", "python-app"} <= _groups_for(path), path


def _imports(source: str, package: tuple[str, ...] = ()) -> set[str]:
    """Every module name ``source`` pulls in: absolute imports, relative
    imports resolved against ``package`` (the package the source sits in),
    and the names pytest loads from ``pytest_plugins``.

    Not seen: imports built at run time (``importlib``, ``__import__``),
    names added with ``pytest_plugins += [...]``, and files read by path rather
    than imported, such as JSON or YAML fixtures.
    """
    modules: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.ImportFrom):
            parts = node.module.split(".") if node.module else []
            if node.level:
                if node.level - 1 > len(package):
                    continue
                parts = [*package[: len(package) - (node.level - 1)], *parts]
            if not parts:
                continue
            module = ".".join(parts)
            modules.add(module)
            modules.update(f"{module}.{alias.name}" for alias in node.names)
        elif isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(
                isinstance(target, ast.Name) and target.id == "pytest_plugins"
                for target in targets
            ):
                modules.update(
                    item.value
                    for item in ast.walk(node.value)
                    if isinstance(item, ast.Constant) and isinstance(item.value, str)
                )
    return modules


def _tests_imports(path: Path, root: Path) -> set[str]:
    return {
        name
        for name in _imports(
            path.read_text(encoding="utf-8"),
            package=path.relative_to(root).parts[:-1],
        )
        if name.split(".")[0] == "tests"
    }


def test_tests_imports_sees_relative_imports_and_pytest_plugins(
    tmp_path: Path,
) -> None:
    """The import walk has to see every way a test module pulls in another:
    absolute and relative imports, and the names pytest loads from
    ``pytest_plugins``."""
    module = tmp_path / "tests" / "integration_tests" / "charts" / "api_tests.py"
    module.parent.mkdir(parents=True)
    module.write_text(
        "import tests.common.logger\n"
        "import os\n"
        "from tests.fixtures import birth_names\n"
        "from superset import db\n"
        "from . import helpers\n"
        "from .fixtures import chart\n"
        "from ..base_tests import SupersetTestCase\n"
        "from ...unit_tests.fixtures import common\n"
        "from ..... import too_far\n"
        'pytest_plugins = "tests.unit_tests.semantic_layers.models_test"\n',
        encoding="utf-8",
    )
    assert _tests_imports(module, tmp_path) == {
        "tests.common.logger",
        "tests.fixtures",
        "tests.fixtures.birth_names",
        "tests.integration_tests.charts",
        "tests.integration_tests.charts.helpers",
        "tests.integration_tests.charts.fixtures",
        "tests.integration_tests.charts.fixtures.chart",
        "tests.integration_tests.base_tests",
        "tests.integration_tests.base_tests.SupersetTestCase",
        "tests.unit_tests.fixtures",
        "tests.unit_tests.fixtures.common",
        "tests.unit_tests.semantic_layers.models_test",
    }

    plugins = tmp_path / "tests" / "conftest.py"
    plugins.write_text(
        'pytest_plugins: list[str] = ["tests.fixtures", "other.plugin"]\n',
        encoding="utf-8",
    )
    assert _tests_imports(plugins, tmp_path) == {"tests.fixtures"}


def test_python_app_covers_unit_test_modules_the_app_suites_import() -> None:
    """The integration suites import some modules from tests/unit_tests/.
    A change to one of those has to keep running them, so every module they
    reach (directly or through another module) must be in "python-app".

    This follows what ``_imports`` can see. A file under tests/unit_tests/
    that an app suite reads by path (a JSON or YAML fixture outside
    tests/unit_tests/fixtures/) or imports at run time is not checked here."""
    root = Path(change_detector.__file__).resolve().parents[1]

    def module_file(module: str) -> Path | None:
        base = root.joinpath(*module.split("."))
        for candidate in (base / "__init__.py", base.with_suffix(".py")):
            if candidate.is_file():
                return candidate
        return None

    pending = [
        path
        for path in (root / "tests").rglob("*.py")
        if not path.relative_to(root).as_posix().startswith("tests/unit_tests/")
    ]
    seen: set[Path] = set()
    while pending:
        path = pending.pop()
        if path in seen:
            continue
        seen.add(path)
        for module in _tests_imports(path, root):
            parts = module.split(".")
            for end in range(2, len(parts) + 1):
                if (found := module_file(".".join(parts[:end]))) and found not in seen:
                    pending.append(found)

    reached = sorted(
        path.relative_to(root).as_posix()
        for path in seen
        if path.relative_to(root).as_posix().startswith("tests/unit_tests/")
    )
    assert reached, "expected the integration suites to import some unit-test modules"
    missing = [
        path
        for path in reached
        if not change_detector.detect_changes(
            [path], change_detector.PATTERNS["python-app"]
        )
    ]
    assert not missing, (
        "Add these to UNIT_TEST_MODULES_SHARED_WITH_APP_SUITES in "
        f"scripts/change_detector.py: {missing}"
    )


def _workflow(name: str) -> dict[str, Any]:
    # pylint: disable=import-outside-toplevel
    import yaml

    return yaml.safe_load(_workflow_path(name).read_text(encoding="utf-8"))


def _workflow_path(name: str) -> Path:
    return Path(change_detector.__file__).parents[1] / ".github/workflows" / name


@pytest.mark.parametrize(
    "path",
    [
        ".github/workflows/superset-translations.yml",
        ".github/workflows/superset-e2e.yml",
        ".github/workflows/superset-app-cli.yml",
        ".github/workflows/superset-python-integrationtest.yml",
    ],
)
def test_workflows_these_tests_read_run_python_unit(path: str) -> None:
    """The tests below pin gates in these workflow files. Python-Unit runs
    them, so a change to one of the files has to set "python"."""
    assert "python" in _groups_for(path)


def test_babel_extract_runs_on_translation_changes() -> None:
    """babel-extract is a required check: on a catalog-only change "python"
    is unset, so every step that reads the change detector must also run on
    "translations"."""
    steps = _workflow("superset-translations.yml")["jobs"]["babel-extract"]["steps"]
    gated = {
        step["name"]: step["if"]
        for step in steps
        if "steps.check.outputs." in str(step.get("if", ""))
    }
    # The steps the check exists for: none may lose its gate, or be gated on
    # something that doesn't read the detector.
    assert {
        "Setup Python",
        "Check messages.pot matches a fresh extraction",
        "Check the do-not-translate registry is respected",
        "Run babel_update against PR source",
        "Check for translation regression",
    } <= set(gated)
    for name, condition in gated.items():
        if name == "Catalog unit tests":
            # Runs only when Python-Unit doesn't.
            assert condition == (
                "steps.check.outputs.translations == 'true' && "
                "steps.check.outputs.python != 'true'"
            )
            continue
        # A term of its own: joined to another one by &&, it would not run the
        # step on "translations" alone.
        terms = [term.strip() for term in condition.split("||")]
        assert "steps.check.outputs.translations == 'true'" in terms, name


# Libraries the tests read .po/.pot catalogs with: polib, and Babel's
# pofile reader (check_pot_drift_test.py uses ``babel.messages.pofile``).
_CATALOG_READERS = ("polib", "babel.messages.pofile")


# Calls that build a path from the object they are called on or their arguments.
_PATH_CALLS = {"glob", "rglob", "join", "joinpath"}


def _assigned_values(tree: ast.AST) -> dict[str, list[ast.expr]]:
    """Every value assigned to each name in ``tree``, whatever the scope."""
    assigned: dict[str, list[ast.expr]] = {}
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value:
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    assigned.setdefault(target.id, []).append(node.value)
    return assigned


def _starts_from_file(
    expression: ast.expr, assigned: dict[str, list[ast.expr]]
) -> bool:
    """Whether ``expression`` uses a ``__file__``, directly or through the
    names in ``assigned``."""
    pending = [expression]
    seen: set[str] = set()
    while pending:
        for node in ast.walk(pending.pop()):
            if isinstance(node, ast.Attribute) and node.attr == "__file__":
                return True
            if isinstance(node, ast.Name) and node.id not in seen:
                if node.id == "__file__":
                    return True
                seen.add(node.id)
                pending.extend(assigned.get(node.id, []))
    return False


def _path_parts(node: ast.AST) -> list[ast.expr]:
    """What ``node`` adds to a path: the right side of a ``/``, or the
    arguments of one of the ``_PATH_CALLS``."""
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        return [node.right]
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in _PATH_CALLS
    ):
        return node.args
    return []


def _refers_to_committed_catalog(source: str) -> bool:
    """Whether ``source`` builds a path to a ``.po``/``.pot`` file starting
    from a ``__file__``, e.g. ``_DIR / "messages.pot"`` or
    ``_DIR.glob("*/LC_MESSAGES/messages.po")``, where ``_DIR`` may be assigned
    in steps. A path under ``tmp_path`` or a bare path string doesn't count.
    Names are matched across the whole module, whatever their scope."""
    if ".po" not in source:
        return False  # skips parsing nearly every test module
    tree = ast.parse(source)
    assigned = _assigned_values(tree)
    return any(
        isinstance(part, ast.Constant)
        and isinstance(part.value, str)
        and part.value.endswith((".po", ".pot"))
        and _starts_from_file(node, assigned)
        for node in ast.walk(tree)
        if isinstance(node, ast.expr)
        for part in _path_parts(node)
    )


def _reads_catalogs(source: str) -> bool:
    """Whether a test module reads catalogs: it imports one of the
    ``_CATALOG_READERS``, in any form (``import polib``, ``from babel.messages
    import pofile``, ``from babel.messages.pofile import read_po``), or refers
    to a committed catalog by path, as a test handing it to a script does."""
    return any(
        name == reader or name.startswith(f"{reader}.")
        for name in _imports(source)
        for reader in _CATALOG_READERS
    ) or _refers_to_committed_catalog(source)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("import polib", True),
        ("from polib import pofile", True),
        ("import babel.messages.pofile", True),
        ("from babel.messages import pofile", True),
        ("from babel.messages.pofile import read_po", True),
        ("from babel.messages.catalog import Catalog", False),
        ("from babel.messages.mofile import write_mo", False),
        ("import polibx", False),
        # Paths built from __file__, directly or through assigned names.
        ('Path(__file__).parents[3] / "superset" / "messages.pot"', True),
        ('Path(change_detector.__file__).parent / "messages.po"', True),
        ('A = Path(__file__)\nB = A / "translations"\nB / "messages.pot"', True),
        ('A: Path = Path(__file__)\nA.glob("*/LC_MESSAGES/messages.po")', True),
        ('A = Path(__file__)\nsorted(A.rglob("*.po"))', True),
        ('Path(__file__).joinpath("translations", "messages.pot")', True),
        ('os.path.join(os.path.dirname(__file__), "messages.po")', True),
        # Throwaway catalogs, bare path strings and other files don't count.
        ('A = Path(__file__)\ntmp_path / "messages.po"', False),
        ('A = tmp_path / "es"\nA / "messages.po"', False),
        ('A = A / "es"\nA / "messages.po"', False),
        ('detect(["superset/translations/messages.pot"], __file__)', False),
        ('Path(__file__).parent / "messages.json"', False),
        ("", False),
    ],
)
def test_reads_catalogs(source: str, expected: bool) -> None:
    assert _reads_catalogs(source) is expected


def test_catalog_unit_tests_cover_every_test_that_reads_a_catalog() -> None:
    """Python-Unit skips a catalog-only change, so babel-extract runs the
    tests that read the committed catalogs. Its target list is written out by
    hand; every test module that reads a catalog, or refers to a committed one
    by path, has to sit under one of them."""
    root = Path(change_detector.__file__).resolve().parents[1]
    steps = _workflow("superset-translations.yml")["jobs"]["babel-extract"]["steps"]
    (command,) = [
        step["run"] for step in steps if step.get("name") == "Catalog unit tests"
    ]
    targets = [word for word in command.split() if word.startswith("tests/")]
    assert targets
    for target in targets:
        assert (root / target).is_dir(), target

    readers = [
        path.relative_to(root).as_posix()
        for path in (root / "tests").rglob("*.py")
        if _reads_catalogs(path.read_text(encoding="utf-8"))
    ]
    assert readers, "expected some tests to read the catalogs"
    missing = [
        path
        for path in readers
        if not any(path.startswith(f"{target}/") for target in targets)
    ]
    assert not missing, (
        "Move these under a path the Catalog unit tests step runs, or add "
        f"their path to it in superset-translations.yml: {missing}"
    )


def test_babel_extract_has_time_for_the_catalog_unit_tests() -> None:
    """babel-extract is a required check. The catalog unit tests are a few
    hundred serial tests on top of a job that took about as long without
    them, so the 10 minutes it had before they were added is too tight."""
    job = _workflow("superset-translations.yml")["jobs"]["babel-extract"]
    assert any(step.get("name") == "Catalog unit tests" for step in job["steps"])
    assert job["timeout-minutes"] >= 15


APP_SUITE_WORKFLOWS = [
    "superset-python-integrationtest.yml",
    "superset-e2e.yml",
    "superset-app-cli.yml",
]


@pytest.mark.parametrize("workflow_file", APP_SUITE_WORKFLOWS)
def test_app_suites_gate_on_python_app(workflow_file: str) -> None:
    """The app suites read "python-app", never "python", and compare it with
    'true': the detector writes nothing for an unset group, and Actions would
    treat any other non-empty string as true."""
    text = _workflow_path(workflow_file).read_text(encoding="utf-8")
    assert not re.search(r"outputs\.python(?![-\w])", text)

    conditions = []
    for job in _workflow(workflow_file)["jobs"].values():
        conditions.append(str(job.get("if", "")))
        conditions.extend(str(step.get("if", "")) for step in job["steps"])
    readers = [
        condition for condition in conditions if "outputs.python-app" in condition
    ]
    assert readers
    for condition in readers:
        assert len(re.findall(r"outputs\.python-app", condition)) == len(
            re.findall(r"outputs\.python-app == 'true'", condition)
        ), condition


@pytest.mark.parametrize(
    "workflow_file,job",
    [
        ("superset-python-integrationtest.yml", "test-mysql"),
        ("superset-python-integrationtest.yml", "test-postgres"),
        ("superset-python-integrationtest.yml", "test-sqlite"),
        ("superset-e2e.yml", "testdata"),
        ("superset-e2e.yml", "playwright-tests"),
        ("superset-e2e.yml", "playwright-tests-gaq"),
    ],
)
def test_app_suite_job_runs_on_python_app(workflow_file: str, job: str) -> None:
    """A skipped job counts as passing, so each suite is pinned by name: one
    gated on another group, or on nothing, would go unnoticed otherwise."""
    condition = str(_workflow(workflow_file)["jobs"][job].get("if", ""))
    assert "needs.changes.outputs.python-app == 'true'" in condition


@pytest.mark.parametrize(
    "path",
    [
        "docs/docs/intro.md",
        "superset/db_engine_specs/postgres.py",
        ".github/workflows/superset-docs-verify.yml",
        ".github/actions/change-detector/action.yml",
        "scripts/change_detector.py",
        "README.md",
        "superset-frontend/packages/superset-core/src/index.ts",
        "superset-frontend/packages/superset-ui-core/src/components/Button/index.tsx",
    ],
)
def test_docs_group_covers_docs_build_inputs(path: str) -> None:
    assert change_detector.detect_changes([path], change_detector.PATTERNS["docs"])


def test_docs_group_skips_unrelated_files() -> None:
    assert not change_detector.detect_changes(
        ["superset/views/core.py", "superset-frontend/src/views/App.tsx"],
        change_detector.PATTERNS["docs"],
    )


def test_docs_build_runs_unless_the_detector_succeeded() -> None:
    """A skipped check counts as passing, so a cancelled `changes` job (its own
    timeout, for example) has to build too, not only a failed one."""
    condition = _workflow("superset-docs-verify.yml")["jobs"]["build-on-pr"]["if"]
    assert "needs.changes.result != 'success'" in condition
