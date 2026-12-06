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
import io
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError, URLError

import pytest

from scripts import change_detector
from superset.utils import json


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


def test_grype_config_changes_trigger_docker_build() -> None:
    """A change to only `.grype.yaml` (the vulnerability-scan config) must
    still be classified as "docker", or an accidental broad exclusion in it
    goes unexercised by CI until it reaches master."""
    assert change_detector.detect_changes(
        [".grype.yaml"],
        change_detector.PATTERNS["docker"],
    )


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


RUNS_URL = (
    "https://api.github.com/repos/apache/superset/actions/workflows/"
    "superset-e2e.yml/runs?branch=master&event=push&per_page=30"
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
        {"message": "Not Found"},
        {"workflow_runs": []},
        {"workflow_runs": [{"id": 499, "head_sha": "x", "conclusion": "cancelled"}]},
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
