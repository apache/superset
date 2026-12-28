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
"""
Tests for the exit status of ``scripts/translations/backfill_all.sh``.

The script runs one backfill per language and prints a result line for each.
A language whose backfill exits non-zero stops early, so its later entries stay
empty. The script must then exit non-zero, after every language has run, so
that the scheduled workflow reports the failure. A language that finishes with
entries left empty is a normal result and keeps the exit status at 0.

The tests run the real script against stub ``npm`` and ``claude`` commands.
Each stub reads its behaviour for a provider and a language from a file.
"""

import shutil
import stat
import subprocess
from pathlib import Path

import pytest

_SCRIPT_PATH = (
    Path(__file__).resolve().parents[4] / "scripts" / "translations" / "backfill_all.sh"
)

# What the stub backfill prints and returns for each behaviour.
_NPM_STUB = """\
#!/bin/bash
lang=""
while [ $# -gt 0 ]; do
  if [ "$1" = "--lang" ]; then lang="$2"; fi
  shift
done
provider=anthropic
if [ -n "${ANTHROPIC_BASE_URL:-}" ]; then provider=llmao; fi
echo "$provider $lang" >> "$STUB_DIR/calls.log"
behaviour=$(cat "$STUB_DIR/behaviour/$provider-$lang" 2>/dev/null || echo ok)
case "$behaviour" in
  ok) echo "Done. Translated: 3, Failed/skipped: 0." ;;
  partial) echo "Done. Translated: 1, Failed/skipped: 2." ;;
  crash) echo "ValueError: invalid literal for int() with base 10: 'one'" >&2; exit 1 ;;
esac
"""

# The Anthropic preflight request: succeeds unless the test writes a status.
_CLAUDE_STUB = """\
#!/bin/bash
cat > /dev/null
exit "$(cat "$STUB_DIR/preflight-status" 2>/dev/null || echo 0)"
"""


def _write_stub(path: Path, text: str) -> None:
    path.write_text(text, encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IEXEC)


def _run(
    tmp_path: Path,
    args: list[str],
    behaviour: dict[str, str],
    *,
    llmao_key: bool = False,
    preflight_status: int = 0,
    github_actions: bool = False,
) -> subprocess.CompletedProcess[str]:
    """Run a copy of the script with stub commands.

    ``behaviour`` maps "<provider>-<lang>" to ok, partial or crash. A language
    without an entry finishes with every entry translated.
    """
    root = tmp_path / "repo"
    (root / "scripts" / "translations").mkdir(parents=True)
    (root / "superset-frontend").mkdir()
    script = root / "scripts" / "translations" / "backfill_all.sh"
    shutil.copy(_SCRIPT_PATH, script)

    stub_dir = tmp_path / "bin"
    (stub_dir / "behaviour").mkdir(parents=True)
    for key, value in behaviour.items():
        (stub_dir / "behaviour" / key).write_text(value, encoding="utf-8")
    (stub_dir / "preflight-status").write_text(str(preflight_status), encoding="utf-8")
    _write_stub(stub_dir / "npm", _NPM_STUB)
    _write_stub(stub_dir / "claude", _CLAUDE_STUB)

    env = {
        "PATH": f"{stub_dir}:/usr/bin:/bin",
        "HOME": str(tmp_path),
        "STUB_DIR": str(stub_dir),
    }
    if llmao_key:
        env["LLMAO_KEY"] = "test-key"
    if github_actions:
        env["GITHUB_ACTIONS"] = "true"

    bash = shutil.which("bash")
    assert bash, "bash is required to run the script under test"
    return subprocess.run(  # noqa: S603
        [bash, str(script), *args],
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )


def _calls(tmp_path: Path) -> list[str]:
    log = tmp_path / "bin" / "calls.log"
    return sorted(log.read_text(encoding="utf-8").splitlines()) if log.exists() else []


def test_backfill_all_help_prints_the_whole_header_comment(tmp_path: Path) -> None:
    """``--help`` prints the header comment after the license, line for line."""
    header: list[str] = []
    for line in _SCRIPT_PATH.read_text(encoding="utf-8").splitlines()[1:]:
        if not line.startswith("#"):
            break
        header.append(line)
    license_end = header.index("# under the License.")
    expected = header[license_end + 2 :]

    proc = _run(tmp_path, ["--help"], {})

    assert proc.returncode == 0, proc.stderr
    assert proc.stdout.splitlines() == expected


def test_backfill_all_exits_zero_when_every_language_finishes(
    tmp_path: Path,
) -> None:
    """Entries left empty are reported but do not fail the run."""
    proc = _run(tmp_path, ["--no-fallback", "es", "fr"], {"anthropic-fr": "partial"})

    assert proc.returncode == 0, proc.stderr
    assert "es ok: [anthropic]" in proc.stdout
    assert "fr failed: [anthropic] Done. Translated: 1, Failed/skipped: 2." in (
        proc.stdout
    )


@pytest.mark.parametrize(
    ("args", "llmao_key", "preflight_status", "provider"),
    [
        pytest.param(
            ["--no-fallback", "es", "fr"], False, 0, "anthropic", id="anthropic"
        ),
        pytest.param(["es", "fr"], True, 1, "llmao", id="llmao-after-failed-preflight"),
    ],
)
def test_backfill_all_exits_one_after_a_language_exits_non_zero(
    tmp_path: Path,
    args: list[str],
    llmao_key: bool,
    preflight_status: int,
    provider: str,
) -> None:
    """The other languages still run, and stderr names the one that stopped."""
    proc = _run(
        tmp_path,
        args,
        {f"{provider}-es": "crash"},
        llmao_key=llmao_key,
        preflight_status=preflight_status,
    )

    assert proc.returncode == 1, proc.stdout
    assert _calls(tmp_path) == [f"{provider} es", f"{provider} fr"]
    assert f"fr ok: [{provider}]" in proc.stdout
    assert f"es failed: [{provider}] exited non-zero: ValueError" in proc.stdout
    assert "The backfill exited non-zero for es." in proc.stderr


def test_backfill_all_annotates_the_error_in_github_actions(tmp_path: Path) -> None:
    """In GitHub Actions, one ``::error::`` annotation names the language."""
    proc = _run(
        tmp_path,
        ["--no-fallback", "es", "fr"],
        {"anthropic-es": "crash"},
        github_actions=True,
    )

    assert proc.returncode == 1, proc.stdout
    errors = [line for line in proc.stderr.splitlines() if line.startswith("::error::")]
    assert len(errors) == 1, proc.stderr
    assert " es." in errors[0]


@pytest.mark.parametrize(
    ("llmao_behaviour", "returncode"),
    [
        pytest.param("ok", 0, id="retry-finishes"),
        pytest.param("partial", 0, id="retry-finishes-with-empty-entries"),
        pytest.param("crash", 1, id="retry-exits-non-zero"),
    ],
)
def test_backfill_all_exit_status_follows_the_fallback_pass(
    tmp_path: Path, llmao_behaviour: str, returncode: int
) -> None:
    """A language's last pass decides whether it finished."""
    proc = _run(
        tmp_path,
        ["es", "fr"],
        {"anthropic-es": "crash", "llmao-es": llmao_behaviour},
        llmao_key=True,
    )

    assert proc.returncode == returncode, proc.stderr
    assert _calls(tmp_path) == ["anthropic es", "anthropic fr", "llmao es"]
    assert "Retrying es on LLMAO" in proc.stderr
