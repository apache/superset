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
"""Tests for docs/scripts/check_knowledge_pages.py."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from textwrap import dedent
from types import ModuleType
from typing import Any

import pytest
import yaml

SCRIPT = (
    Path(__file__).resolve().parents[3]
    / "docs"
    / "scripts"
    / "check_knowledge_pages.py"
)
KNOWLEDGE = "docs/developer_docs/knowledge"
PAGE = f"{KNOWLEDGE}/domains/area/claim.md"
PRINCIPLE = f"{KNOWLEDGE}/principles/rule.md"
DISCUSSION = "https://lists.apache.org/thread/example"
BODY = "\n## Statement\n\nA claim.\n\n## Rationale\n\nA reason.\n"
UPHELD = "\n## Where the code upholds it\n\n"
PRINCIPLE_BODY = f"{BODY}{UPHELD}[The claim](../domains/area/claim.md)\n"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("check_knowledge_pages", SCRIPT)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


ckp = _load()

PY_SOURCE = """
import os
from collections import OrderedDict

LIMIT = 10
typed: int = 1
declared_only: str
first, second = 1, 2


def module_function():
    local_value = 1

    def inner_helper():
        pass

    return local_value


async def async_function():
    pass


class Base:
    def inherited(self):
        pass


class Outer(Base):
    attr = 1
    typed_attr: int = 2

    def method(self):
        method_local = 1
        self.instance_attr = method_local

    async def async_method(self):
        pass

    class Inner:
        class Deepest:
            value = 1

    if os.environ:
        conditional = 1


Outer.patched = 3
"""

TS_SOURCE = """
import { imported } from './x';
import type ImportedType from './y';
import { type AlsoImported } from './z';

export function plainFunction() {}
function* generatorFunction() {}
export async function asyncFunction() {}
export interface Props {}
export type Alias = string;
export enum Color {
  Red,
}
declare namespace Space {}
export const constValue = 1;
let letValue = 2;
var varValue = 3;
export const enum ConstEnum {
  A,
}
const { destructured } = obj;
try {
  run();
} catch (caught) {}
// const commentedOut = 1;

export default abstract class Widget extends Base {
  static defaultProps = {};

  private readonly count: number;

  protected static override async load(): Promise<void> {}

  public get size() {
    const insideGetter = 1;
    return insideGetter;
  }

  set size(value: number) {}

  #secret = 1;

  declare field?: string;

  handleClick = () => {
    const localInArrow = 2;
  };

  abstract render(): void;
}

interface Shape {
  kind: string;
  area?(): number;
  readonly sides: number;
  'quotedMember': boolean;
  nested: {
    depth: number;
  };
}

enum Direction {
  Up = 'UP',
  Down,
}

const shorthandValue = 1;
export const config = {
  shorthandValue,
  'quotedKey': 2,
  "doubleQuoted": 3,
  method() {
    return 1;
  },
  async asyncMethod() {},
  get accessor() {
    return 1;
  },
  arrow: () => {
    const hidden = 1;
  },
  nested: {
    inner: 1,
  },
  ...spread,
} as const;

const sharedControl: SharedControlConfig<'CheckboxControl'> =
  {
    type: 'CheckboxControl',
    label: 'x',
  };

const rv: { annotationOnly: string } = {
  initKey: 'a',
};

let typedOnly: {
  annotated: string;
};

export const multi: Config<
  'A' | 'B',
  Meta
> = {
  multiKey: 1,
};

export default class Foo
  extends Bar
  implements Baz
{
  fooMember = 1;
}

export interface QueryObject
  extends QueryFields, TimeRange {
  /**
   * A documented member.
   */
  row_limit?: number;
}

export const mixin: Pick<BaseControlConfig, 'mapStateToProps'> &
  Partial<ExtraControlProps> = {
  isTemporal: true,
};

const inline = { value: 'b', label: 'x' } as T;
enum E { A, B }
const commented = { trailing: 1 }; // a note with a brace {

const withTemplate = {
  sql: `
SELECT 1
`,
  after: 1,
};

const CODE = /`([^`]+)`/g;
const quoted = s.replace(/"/g, '""');
const ratio = total / count / 2;
const afterRegex = {
  regexSafe: 1,
};

const handler = useCallback(() => {
  const notMember = 1;
  doSomething();
}, []);

const arrowConst = () => {
  return 1;
};

const firstContainer = {
  onlyFirst: 1,
};

const secondContainer = {
  onlySecond: 2,
};

const firstOfMany = 1,
  secondOfMany = 2;

ChartLike.createSelector = function namedExpression() {};

interface Constructible {
  new (value: number): Constructible;
}
"""


def write(root: Path, relative: str, text: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def valid_meta(**changes: Any) -> dict[str, Any]:
    """Return the front matter of a valid page with the given changes.

    A behavior note supports the principle that the repo fixture writes, and
    an accepted page links a discussion, unless the changes set those fields.
    """
    meta: dict[str, Any] = {
        "title": "A claim",
        "status": "implemented",
        "scope": ["dashboards"],
        "evidence": [{"path": "src/app.py", "symbol": "module_function"}],
    }
    meta.update(changes)
    if meta["status"] == "implemented":
        meta.setdefault("supports", [PRINCIPLE])
    if meta["status"] == "accepted":
        meta.setdefault("discussion", DISCUSSION)
    return meta


def principle_meta(**changes: Any) -> dict[str, Any]:
    meta: dict[str, Any] = {
        "title": "A rule",
        "status": "under-discussion",
        "scope": ["dashboards"],
        "evidence": [{"url": "https://github.com/apache/superset/pull/1"}],
        "discussion": DISCUSSION,
    }
    meta.update(changes)
    return meta


def page_text(meta: dict[str, Any], body: str = BODY) -> str:
    return f"---\n{yaml.safe_dump(meta, sort_keys=False)}---\n{body}"


def write_page(
    root: Path, meta: dict[str, Any], body: str = BODY, page: str = PAGE
) -> None:
    write(root, page, page_text(meta, body))


def findings(root: Path, page: str = PAGE) -> list[Any]:
    return [finding for finding in ckp.check(root) if finding.page == page]


def problems(root: Path, page: str = PAGE) -> list[str]:
    return [f"{finding.where}: {finding.problem}" for finding in findings(root, page)]


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    write(tmp_path, "src/app.py", PY_SOURCE)
    write(tmp_path, "src/widget.tsx", TS_SOURCE)
    write_page(tmp_path, principle_meta(), body=PRINCIPLE_BODY, page=PRINCIPLE)
    return tmp_path


def test_valid_page_passes(repo: Path) -> None:
    write_page(repo, valid_meta())
    assert ckp.check(repo) == []


def test_exempt_pages_are_skipped(repo: Path) -> None:
    write(repo, f"{KNOWLEDGE}/index.md", "no front matter")
    write(repo, f"{KNOWLEDGE}/domains/index.md", "no front matter")
    write(repo, f"{KNOWLEDGE}/glossary.md", "no front matter")
    pages = ckp.find_pages(repo)
    assert pages.claims == (PRINCIPLE,)
    assert len(pages.exempt) == 3
    assert ckp.check(repo) == []


ORIENTATION_PAGES = [
    f"{KNOWLEDGE}/core.md",
    f"{KNOWLEDGE}/architecture.md",
    f"{KNOWLEDGE}/guidelines/index.md",
    f"{KNOWLEDGE}/guidelines/testing.md",
    f"{KNOWLEDGE}/workflows/adding-a-visualization-plugin.md",
    f"{KNOWLEDGE}/workflows/frontend/setup.mdx",
]


def test_orientation_pages_are_skipped(repo: Path) -> None:
    for page in ORIENTATION_PAGES:
        write(repo, page, "no front matter")
    pages = ckp.find_pages(repo)
    assert pages.claims == (PRINCIPLE,)
    assert sorted(pages.exempt) == sorted(ORIENTATION_PAGES)
    assert ckp.check(repo) == []
    assert ckp.check_files(repo, ORIENTATION_PAGES) == []


@pytest.mark.parametrize(
    "page",
    [
        f"{KNOWLEDGE}/domains/area/core.md",
        f"{KNOWLEDGE}/domains/architecture.md",
        f"{KNOWLEDGE}/domains/guidelines/claim.md",
        f"{KNOWLEDGE}/domains/area/workflows/claim.md",
        f"{KNOWLEDGE}/guidelines.md",
        f"{KNOWLEDGE}/domains/area/core.mdx",
        f"{KNOWLEDGE}/core.md.md",
        f"{KNOWLEDGE}/indexes.md",
    ],
)
def test_orientation_names_elsewhere_are_claim_pages(repo: Path, page: str) -> None:
    write(repo, page, "no front matter")
    assert page in ckp.find_pages(repo).claims
    assert "front matter: the page has no front matter" in problems(repo, page)


def test_orientation_pages_may_be_mdx(repo: Path) -> None:
    pages = [
        f"{KNOWLEDGE}/index.mdx",
        f"{KNOWLEDGE}/glossary.mdx",
        f"{KNOWLEDGE}/core.mdx",
        f"{KNOWLEDGE}/architecture.mdx",
        f"{KNOWLEDGE}/domains/area/index.mdx",
    ]
    for page in pages:
        write(repo, page, "no front matter")
    assert sorted(ckp.find_pages(repo).exempt) == sorted(pages)
    assert ckp.check(repo) == []


def test_glossary_in_a_subfolder_is_a_claim_page(repo: Path) -> None:
    page = f"{KNOWLEDGE}/domains/glossary.md"
    write(repo, page, "no front matter")
    assert ckp.find_pages(repo).claims == (page, PRINCIPLE)
    assert "front matter: the page has no front matter" in problems(repo, page)


def test_page_without_front_matter_fails(repo: Path) -> None:
    write(repo, PAGE, BODY)
    assert problems(repo) == ["front matter: the page has no front matter"]


def test_mdx_page_is_a_claim_page(repo: Path) -> None:
    page = f"{KNOWLEDGE}/domains/area/claim.mdx"
    write(repo, page, BODY)
    assert ckp.find_pages(repo).claims == (page, PRINCIPLE)


@pytest.mark.parametrize("field", ["title", "status", "scope", "evidence"])
def test_missing_required_field_fails(repo: Path, field: str) -> None:
    meta = valid_meta()
    del meta[field]
    write_page(repo, meta)
    assert [f.where for f in findings(repo)] == [f"front matter field {field}"]


@pytest.mark.parametrize(
    "changes",
    [{"title": "  "}, {"scope": []}, {"scope": ["ok", ""]}, {"evidence": []}],
)
def test_empty_required_field_fails(repo: Path, changes: dict[str, Any]) -> None:
    write_page(repo, valid_meta(**changes))
    field = next(iter(changes))
    assert [f.where for f in findings(repo)] == [f"front matter field {field}"]


def test_invalid_status_fails(repo: Path) -> None:
    write_page(repo, valid_meta(status="done"))
    assert problems(repo) == ["front matter field status: status 'done' is not valid"]


def test_superseded_page_with_replacement_passes(repo: Path) -> None:
    other = f"{KNOWLEDGE}/domains/area/new.md"
    write_page(repo, valid_meta(), page=other)
    write_page(repo, valid_meta(status="superseded", superseded_by=other))
    assert ckp.check(repo) == []


def test_superseded_without_replacement_fails(repo: Path) -> None:
    write_page(repo, valid_meta(status="superseded"))
    assert problems(repo) == [
        "front matter field superseded_by: a superseded page must name the page "
        "that replaces it"
    ]


@pytest.mark.parametrize(
    "target, problem",
    [
        (f"{KNOWLEDGE}/domains/area/gone.md", "is not a claim page under"),
        (PAGE, "superseded_by names the page itself"),
        (f"{KNOWLEDGE}/index.md", "is an orientation page, not a claim page"),
        (f"{KNOWLEDGE}/workflows/guide.md", "is an orientation page, not a claim page"),
        ("/abs/page.md", "is not a repository-relative path"),
    ],
)
def test_superseded_by_must_name_another_claim_page(
    repo: Path, target: str, problem: str
) -> None:
    write(repo, f"{KNOWLEDGE}/index.md", "index")
    write(repo, f"{KNOWLEDGE}/workflows/guide.md", "guide")
    write_page(repo, valid_meta(status="superseded", superseded_by=target))
    [finding] = findings(repo)
    assert finding.where == "front matter field superseded_by"
    assert problem in finding.problem


def test_superseded_by_on_a_page_that_is_not_superseded_fails(repo: Path) -> None:
    other = f"{KNOWLEDGE}/domains/area/new.md"
    write_page(repo, valid_meta(), page=other)
    write_page(repo, valid_meta(superseded_by=other))
    assert problems(repo) == [
        "front matter field superseded_by: superseded_by is set on a page that is "
        "not superseded"
    ]


@pytest.mark.parametrize("missing", ["Statement", "Rationale"])
def test_missing_heading_fails(repo: Path, missing: str) -> None:
    write_page(repo, valid_meta(), body=BODY.replace(f"## {missing}", "## Other"))
    assert problems(repo) == [
        f"heading ## {missing}: the page has no ## {missing} heading"
    ]


def test_duplicate_heading_fails(repo: Path) -> None:
    write_page(repo, valid_meta(), body=BODY + "\n## Statement\n\nAgain.\n")
    assert problems(repo) == [
        "heading ## Statement: the page has 2 ## Statement headings"
    ]


def test_heading_inside_a_code_fence_does_not_count(repo: Path) -> None:
    body = dedent(
        """
        ```markdown
        ## Statement
        ```

        ~~~
        ## Rationale
        ~~~

        ## Rationale

        A reason.
        """
    )
    write_page(repo, valid_meta(), body=body)
    assert problems(repo) == [
        "heading ## Statement: the page has no ## Statement heading"
    ]


@pytest.mark.parametrize(
    "entry, problem",
    [
        (
            {"path": "src/app.py", "url": "https://example.com"},
            "both path and url",
        ),
        ({"symbol": "module_function"}, "neither path nor url"),
        ({"path": "src/app.py", "line": 3}, "unknown keys: line"),
        ({"url": "ftp://example.com/x"}, "is not an http or https URL"),
        ({"url": "https://example.com", "symbol": "x"}, "cannot carry a symbol"),
        ({"url": "https://example.com", "revision": "abc"}, "cannot carry a revision"),
        ({"path": "/etc/passwd"}, "is not repository-relative"),
        ({"path": "../outside.py"}, "is not repository-relative"),
        ({"path": "src/app.py", "revision": 1234567}, "revision is not a string"),
        ({"path": "src/app.py", "symbol": "a..b"}, "is not identifiers joined"),
        ("src/app.py", "the entry is not a mapping"),
    ],
)
def test_malformed_evidence_entry_fails(repo: Path, entry: Any, problem: str) -> None:
    write_page(repo, valid_meta(evidence=[entry]))
    [finding] = findings(repo)
    assert finding.where.startswith("evidence entry 1")
    assert problem in finding.problem


def test_missing_path_fails(repo: Path) -> None:
    write_page(repo, valid_meta(evidence=[{"path": "src/gone.py"}]))
    assert problems(repo) == [
        "evidence entry 1 (path src/gone.py): path src/gone.py does not exist in "
        "the working tree"
    ]


@pytest.mark.parametrize(
    "symbol, declared",
    [
        ("module_function", True),
        ("async_function", True),
        ("LIMIT", True),
        ("typed", True),
        ("declared_only", True),
        ("Outer", True),
        ("Outer.method", True),
        ("Outer.async_method", True),
        ("Outer.attr", True),
        ("Outer.typed_attr", True),
        ("Outer.Inner.Deepest", True),
        ("Outer.Inner.Deepest.value", True),
        ("inner_helper", True),
        ("local_value", True),
        ("method_local", True),
        ("method", False),
        ("attr", False),
        ("Outer.inherited", False),
        ("Outer.method_local", False),
        ("Outer.instance_attr", False),
        ("Outer.patched", False),
        ("Outer.conditional", False),
        ("Outer.Deepest", False),
        ("module_function.local_value", False),
        ("first", False),
        ("os", False),
        ("OrderedDict", False),
        ("missing", False),
    ],
)
def test_python_symbol_rule(symbol: str, declared: bool) -> None:
    assert ckp.resolve_python(PY_SOURCE, symbol.split(".")) is declared


def test_missing_python_symbol_is_an_error(repo: Path) -> None:
    write_page(
        repo, valid_meta(evidence=[{"path": "src/app.py", "symbol": "Outer.missing"}])
    )
    [finding] = findings(repo)
    assert finding.problem == "symbol Outer.missing is not declared in src/app.py"


def test_python_file_that_does_not_parse_is_an_error(repo: Path) -> None:
    write(repo, "src/broken.py", "def (:\n")
    write_page(repo, valid_meta(evidence=[{"path": "src/broken.py", "symbol": "x"}]))
    [finding] = findings(repo)
    assert "does not parse as Python" in finding.problem


@pytest.mark.parametrize(
    "symbol, declared",
    [
        ("plainFunction", True),
        ("generatorFunction", True),
        ("asyncFunction", True),
        ("Props", True),
        ("Alias", True),
        ("Color", True),
        ("Space", True),
        ("constValue", True),
        ("letValue", True),
        ("varValue", True),
        ("ConstEnum", True),
        ("Widget", True),
        ("insideGetter", True),
        ("imported", False),
        ("ImportedType", False),
        ("AlsoImported", False),
        ("destructured", False),
        ("caught", False),
        ("commentedOut", False),
        ("Widget.defaultProps", True),
        ("Widget.count", True),
        ("Widget.load", True),
        ("Widget.size", True),
        ("Widget.#secret", True),
        ("Widget.field", True),
        ("Widget.handleClick", True),
        ("Widget.render", True),
        ("Widget.insideGetter", False),
        ("Widget.localInArrow", False),
        ("Shape.kind", True),
        ("Shape.area", True),
        ("Shape.sides", True),
        ("Shape.quotedMember", True),
        ("Shape.nested", True),
        ("Shape.nested.depth", True),
        ("Shape.depth", False),
        ("Direction.Up", True),
        ("Direction.Down", True),
        ("config.shorthandValue", True),
        ("config.quotedKey", True),
        ("config.doubleQuoted", True),
        ("config.method", True),
        ("config.asyncMethod", True),
        ("config.accessor", True),
        ("config.arrow", True),
        ("config.nested", True),
        ("config.nested.inner", True),
        ("config.inner", False),
        ("config.hidden", False),
        ("config.arrow.hidden", False),
        ("config.spread", False),
        ("sharedControl.type", True),
        ("sharedControl.label", True),
        ("rv.initKey", True),
        ("rv.annotationOnly", False),
        ("typedOnly", True),
        ("typedOnly.annotated", False),
        ("multi.multiKey", True),
        ("Foo.fooMember", True),
        ("QueryObject.row_limit", True),
        ("mixin.isTemporal", True),
        ("inline.value", True),
        ("inline.label", True),
        ("E.A", True),
        ("E.B", True),
        ("commented.trailing", True),
        ("withTemplate.sql", True),
        ("withTemplate.after", True),
        ("afterRegex.regexSafe", True),
        ("handler.notMember", False),
        ("handler.doSomething", False),
        ("arrowConst.return", False),
        ("firstContainer.onlyFirst", True),
        ("firstContainer.onlySecond", False),
        ("plainFunction.anything", False),
        ("firstOfMany", True),
        ("secondOfMany", False),
        ("namedExpression", True),
        ("Constructible.new", True),
    ],
)
def test_typescript_symbol_rule(symbol: str, declared: bool) -> None:
    assert ckp.resolve_typescript(TS_SOURCE, symbol.split(".")) is declared


def test_missing_typescript_symbol_is_an_error(repo: Path) -> None:
    write_page(
        repo,
        valid_meta(evidence=[{"path": "src/widget.tsx", "symbol": "Widget.missing"}]),
    )
    [finding] = findings(repo)
    assert finding.problem == "symbol Widget.missing is not declared in src/widget.tsx"


def test_symbol_on_an_unsupported_suffix_fails(repo: Path) -> None:
    write(repo, "config/settings.yaml", "key: 1\n")
    write_page(
        repo,
        valid_meta(evidence=[{"path": "config/settings.yaml", "symbol": "key"}]),
    )
    [finding] = findings(repo)
    assert finding.problem == "cannot resolve symbols in .yaml files"
    assert "Cite a .py or .ts file" in finding.action


def test_every_finding_names_the_page_the_entry_and_an_action(repo: Path) -> None:
    meta = valid_meta(
        status="maybe",
        scope=None,
        evidence=[
            {"path": "src/gone.py"},
            {"path": "src/app.py", "line": 3},
            {"path": "src/app.py", "symbol": "nowhere"},
            {"path": "src/widget.tsx", "symbol": "Widget.nowhere"},
        ],
    )
    write_page(repo, meta, body="\n## Statement\n\nOnly a statement.\n")
    found = findings(repo)
    assert len(found) == 7
    for finding in found:
        assert finding.page == PAGE
        assert finding.where
        assert finding.action
        line = finding.render()
        assert line.startswith(f"ERROR {PAGE}: ")
        assert finding.where in line
        assert finding.action in line


def test_changed_lists_citing_pages_and_symbols(repo: Path) -> None:
    write_page(
        repo,
        valid_meta(
            evidence=[
                {"path": "src/app.py", "symbol": "module_function"},
                {"path": "src/app.py", "symbol": "Outer.method"},
                {"path": "src/app.py"},
                {"url": "https://example.com"},
            ]
        ),
    )
    expected = {"src/app.py": [(PAGE, ["module_function", "Outer.method"])]}
    assert ckp.cited_by(repo, ["./src/app.py"]) == expected
    assert ckp.cited_by(repo, ["src\\app.py"]) == expected


def test_changed_ignores_revision_pinned_entries(repo: Path) -> None:
    write_page(
        repo,
        valid_meta(evidence=[{"path": "src/app.py", "revision": "abc"}]),
    )
    assert ckp.cited_by(repo, ["src/app.py"]) == {}


def test_changed_ignores_knowledge_pages(repo: Path) -> None:
    write_page(repo, valid_meta(evidence=[{"path": f"{KNOWLEDGE}/glossary.md"}]))
    assert ckp.cited_by(repo, [f"{KNOWLEDGE}/glossary.md", PAGE]) == {}


def test_changed_prints_the_listing(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_page(repo, valid_meta())
    assert ckp.main(["--root", str(repo), "--changed", "src/app.py"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert "update it in the same pull request" in lines[0]
    assert "a principle changes only after a public discussion" in lines[0]
    assert lines[1:] == ["src/app.py", f"  {PAGE} (module_function)"]


def test_changed_prints_nothing_for_an_uncited_file(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_page(repo, valid_meta())
    assert ckp.main(["--root", str(repo), "--changed", "src/widget.tsx"]) == 0
    assert capsys.readouterr().out == ""


def test_changed_exits_zero_with_a_broken_page(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write(repo, f"{KNOWLEDGE}/broken.md", "---\ntitle: [unclosed\n---\n")
    write_page(repo, valid_meta())
    assert ckp.main(["--root", str(repo), "--changed", "src/app.py"]) == 0
    assert f"  {PAGE} (module_function)" in capsys.readouterr().out


def test_main_fails_on_an_error(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_page(repo, valid_meta(evidence=[{"path": "src/gone.py"}]))
    assert ckp.main(["--root", str(repo)]) == 1
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith(f"ERROR {PAGE}: evidence entry 1 (path src/gone.py): ")
    assert out[-1] == "knowledge pages: 2 claim pages, 0 exempt; 1 errors"


def test_heading_inside_an_html_comment_does_not_count(repo: Path) -> None:
    body = dedent(
        """
        <!--
        ## Statement
        -->

        <!-- ## Rationale -->

        ## Rationale <!-- a note -->

        A reason.
        """
    )
    write_page(repo, valid_meta(), body=body)
    assert problems(repo) == [
        "heading ## Statement: the page has no ## Statement heading"
    ]


def test_fence_marker_inside_an_html_comment_opens_no_fence(repo: Path) -> None:
    write_page(repo, valid_meta(), body="\n<!--\n```\n-->\n" + BODY)
    assert ckp.check(repo) == []


@pytest.mark.parametrize(
    "heading", ["## Statement ##", "   ## Statement", "##Statement"]
)
def test_other_heading_forms_do_not_count(repo: Path, heading: str) -> None:
    write_page(repo, valid_meta(), body=BODY.replace("## Statement", heading))
    assert problems(repo) == [
        "heading ## Statement: the page has no ## Statement heading"
    ]


def test_front_matter_that_is_not_valid_yaml_names_the_line(repo: Path) -> None:
    write(repo, PAGE, "---\ntitle: A claim\nstatus: implemented: twice\n---\n" + BODY)
    [finding] = findings(repo)
    assert finding.where == "front matter"
    assert finding.problem == (
        "the front matter is not valid YAML: mapping values are not allowed here "
        "at line 3, column 20"
    )
    assert finding.action.startswith("Fix the YAML there")


def test_front_matter_that_is_not_a_mapping_fails(repo: Path) -> None:
    write(repo, PAGE, "---\n- a\n- b\n---\n" + BODY)
    [finding] = findings(repo)
    assert finding.problem == "the front matter is not a mapping of fields"
    assert finding.action.startswith("Write the front matter as YAML fields")


def test_page_that_is_not_utf8_fails_without_a_traceback(repo: Path) -> None:
    page = repo / PAGE
    page.parent.mkdir(parents=True)
    page.write_bytes(b"---\ntitle: caf\xe9\n---\n")
    assert problems(repo) == ["file: the page is not valid UTF-8 (byte 14)"]


@pytest.mark.parametrize(
    "revision", ["HEAD", "master", "HEAD~0", "abc1234", "-abc", "0" * 39, "A" * 40]
)
def test_revision_must_be_a_full_commit_hash(repo: Path, revision: str) -> None:
    write_page(
        repo, valid_meta(evidence=[{"path": "src/app.py", "revision": revision}])
    )
    [finding] = findings(repo)
    assert (
        finding.problem == f"revision {revision} is not a full 40-character commit hash"
    )


def test_pinned_entry_skips_the_path_and_symbol_checks(repo: Path) -> None:
    pinned = {"path": "src/deleted.py", "symbol": "gone", "revision": "0123456789" * 4}
    write_page(repo, valid_meta(evidence=[pinned]))
    assert ckp.check(repo) == []


@pytest.mark.parametrize(
    "entry", [{"path": "src"}, {"path": "src", "symbol": "x"}, {"path": "."}]
)
def test_path_must_be_a_file(repo: Path, entry: dict[str, str]) -> None:
    write_page(repo, valid_meta(evidence=[entry]))
    [finding] = findings(repo)
    assert finding.problem == f"path {entry['path']} is not a file"


@pytest.mark.parametrize(
    "path, normal",
    [
        ("./src/app.py", "src/app.py"),
        ("src//app.py", "src/app.py"),
        ("src/./app.py", "src/app.py"),
        ("src/", "src"),
    ],
)
def test_path_must_be_in_normal_form(repo: Path, path: str, normal: str) -> None:
    write_page(repo, valid_meta(evidence=[{"path": path}]))
    [finding] = findings(repo)
    assert finding.problem == f"path {path} is not in normal form"
    assert finding.action == f"Write it as {normal}"


def test_superseded_by_without_a_status_names_no_status(repo: Path) -> None:
    other = f"{KNOWLEDGE}/domains/area/new.md"
    write_page(repo, valid_meta(), page=other)
    meta = valid_meta(superseded_by=other)
    del meta["status"]
    write_page(repo, meta)
    assert "superseded_by is set on a page that is not superseded" in problems(repo)[1]


def test_files_mode_checks_a_changed_page_in_full(repo: Path) -> None:
    write_page(
        repo,
        valid_meta(evidence=[{"path": "src/widget.tsx", "symbol": "Widget.missing"}]),
        body=BODY.replace("## Rationale", "## Other"),
    )
    assert [f.where for f in ckp.check_files(repo, [PAGE])] == [
        "heading ## Rationale",
        "evidence entry 1 (path src/widget.tsx, symbol Widget.missing)",
    ]


def test_files_mode_checks_only_citations_into_a_changed_python_file(
    repo: Path,
) -> None:
    pinned = {"path": "src/app.py", "symbol": "old", "revision": "0123456789" * 4}
    write_page(
        repo,
        valid_meta(
            evidence=[
                {"path": "src/app.py", "symbol": "renamed_away"},
                pinned,
                {"path": "src/widget.tsx", "symbol": "Widget.missing"},
            ]
        ),
        body="No headings.\n",
    )
    found = ckp.check_files(repo, ["./src/app.py"])
    assert [(f.page, f.where) for f in found] == [
        (PAGE, "evidence entry 1 (path src/app.py, symbol renamed_away)")
    ]


def test_files_mode_ignores_typescript_and_uncited_files(repo: Path) -> None:
    write_page(
        repo,
        valid_meta(evidence=[{"path": "src/widget.tsx", "symbol": "Widget.missing"}]),
    )
    write(repo, "src/other.py", "x = 1\n")
    assert ckp.check_files(repo, ["src/widget.tsx", "src/other.py", "README.md"]) == []


def test_files_mode_skips_a_broken_page_it_does_not_check_in_full(repo: Path) -> None:
    write(repo, f"{KNOWLEDGE}/broken.md", "---\ntitle: [unclosed\n---\n")
    write_page(repo, valid_meta())
    assert ckp.check_files(repo, ["src/app.py"]) == []


def test_files_mode_reports_a_finding_once(repo: Path) -> None:
    write_page(
        repo, valid_meta(evidence=[{"path": "src/app.py", "symbol": "renamed_away"}])
    )
    assert len(ckp.check_files(repo, [PAGE, "src/app.py"])) == 1


def test_files_mode_ignores_exempt_pages(repo: Path) -> None:
    write(repo, f"{KNOWLEDGE}/index.md", "no front matter")
    assert ckp.check_files(repo, [f"{KNOWLEDGE}/index.md"]) == []


def test_main_with_files_fails_on_a_broken_citation(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_page(
        repo, valid_meta(evidence=[{"path": "src/app.py", "symbol": "renamed_away"}])
    )
    assert ckp.main(["--root", str(repo), "--", "src/app.py"]) == 1
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith(f"ERROR {PAGE}: evidence entry 1 (path src/app.py, ")
    assert out[-1] == "knowledge pages: 1 files; 1 errors"


def test_file_names_that_start_with_a_dash_are_files(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_page(repo, valid_meta())
    args = ["--root", str(repo)]
    assert ckp.main([*args, "--", "-notes.ts", "src/app.py"]) == 0
    assert ckp.main([*args, "--changed", "--", "-notes.ts", "src/app.py"]) == 0
    assert f"  {PAGE} (module_function)" in capsys.readouterr().out


def test_files_mode_leaves_a_malformed_citation_to_the_page_check(repo: Path) -> None:
    write_page(repo, valid_meta(evidence=[{"path": "src/app.py", "symbol": "a..b"}]))
    assert ckp.check_files(repo, ["src/app.py"]) == []
    assert len(ckp.check_files(repo, [PAGE])) == 1


def test_behavior_note_that_supports_principles_passes(repo: Path) -> None:
    other = f"{KNOWLEDGE}/principles/other.md"
    write_page(repo, principle_meta(), page=other)
    write_page(repo, valid_meta(supports=[PRINCIPLE, f"./{other}"]))
    assert ckp.check(repo) == []


@pytest.mark.parametrize(
    "supports, problem",
    [
        (None, "a behavior note must name the principles it supports"),
        ([], "a behavior note must name the principles it supports"),
        ("principles/rule.md", "supports is not a list"),
        ({"rule": PRINCIPLE}, "supports is not a list"),
        ([""], "entry 1 is not a path"),
        (["/abs/rule.md"], "/abs/rule.md is not a repository-relative path"),
        (
            [f"{KNOWLEDGE}/principles/index.md"],
            f"{KNOWLEDGE}/principles/index.md is an orientation page, not a principle",
        ),
        (
            [f"{KNOWLEDGE}/principles/gone.md"],
            f"{KNOWLEDGE}/principles/gone.md is not a principle under "
            f"{KNOWLEDGE}/principles",
        ),
        (
            [f"{KNOWLEDGE}/domains/area/other.md"],
            f"{KNOWLEDGE}/domains/area/other.md is not a principle under "
            f"{KNOWLEDGE}/principles",
        ),
    ],
)
def test_behavior_note_must_support_existing_principles(
    repo: Path, supports: Any, problem: str
) -> None:
    write(repo, f"{KNOWLEDGE}/principles/index.md", "index")
    write_page(repo, valid_meta(), page=f"{KNOWLEDGE}/domains/area/other.md")
    meta = valid_meta(supports=supports)
    if supports is None:
        del meta["supports"]
    write_page(repo, meta)
    assert problems(repo) == [f"front matter field supports: {problem}"]


@pytest.mark.parametrize(
    "page, meta",
    [
        (PRINCIPLE, principle_meta(supports=[PRINCIPLE])),
        (PRINCIPLE, principle_meta(supports=[])),
        (PRINCIPLE, principle_meta(supports=None)),
        (PAGE, valid_meta(status="under-discussion", supports=[PRINCIPLE])),
        (f"{KNOWLEDGE}/decisions/choice.md", valid_meta(supports=[PRINCIPLE])),
    ],
)
def test_supports_on_a_page_that_is_not_a_behavior_note_fails(
    repo: Path, page: str, meta: dict[str, Any]
) -> None:
    write_page(repo, meta, page=page)
    assert problems(repo, page) == [
        "front matter field supports: supports is set on a page that is not a "
        "behavior note"
    ]


def test_records_outside_principles_and_notes_need_no_supports(repo: Path) -> None:
    for folder in ("decisions", "topics"):
        meta = valid_meta()
        del meta["supports"]
        write_page(repo, meta, page=f"{KNOWLEDGE}/{folder}/record.md")
    assert ckp.check(repo) == []


@pytest.mark.parametrize(
    "discussion",
    [DISCUSSION, "http://lists.apache.org/thread/example"],
)
def test_principle_and_accepted_page_with_a_discussion_url_pass(
    repo: Path, discussion: str
) -> None:
    write_page(repo, principle_meta(discussion=discussion), page=PRINCIPLE)
    write_page(repo, valid_meta(status="accepted", discussion=discussion))
    assert ckp.check(repo) == []


@pytest.mark.parametrize(
    "page, meta",
    [
        (PRINCIPLE, principle_meta()),
        (PRINCIPLE, principle_meta(status="accepted")),
        (PAGE, valid_meta(status="accepted")),
    ],
)
@pytest.mark.parametrize(
    "discussion, problem",
    [
        (None, "must link its public discussion"),
        ("", "must link its public discussion"),
        ("the dev@ thread", "discussion the dev@ thread is not an http or https URL"),
        (["https://example.com"], "is not an http or https URL"),
    ],
)
def test_principle_and_accepted_page_need_a_discussion_url(
    repo: Path, page: str, meta: dict[str, Any], discussion: Any, problem: str
) -> None:
    meta = {**meta, "discussion": discussion}
    if discussion is None:
        del meta["discussion"]
    write_page(repo, meta, page=page)
    [finding] = findings(repo, page)
    assert finding.where == "front matter field discussion"
    assert problem in finding.problem
    assert "dev@ thread, GitHub Discussion, or SIP" in finding.action


def test_discussion_is_optional_on_other_pages(repo: Path) -> None:
    write_page(repo, valid_meta())
    write_page(
        repo,
        valid_meta(status="under-discussion"),
        page=f"{KNOWLEDGE}/topics/direction.md",
    )
    assert ckp.check(repo) == []


def notes(repo: Path, count: int, folder: str = f"{KNOWLEDGE}/domains/area") -> None:
    for number in range(count):
        write_page(repo, valid_meta(), page=f"{folder}/note-{number:02}.md")


def test_folder_with_ten_behavior_notes_passes(repo: Path) -> None:
    notes(repo, 10)
    write_page(repo, valid_meta(status="under-discussion"))
    notes(repo, 10, folder=f"{KNOWLEDGE}/domains/other")
    assert ckp.check(repo) == []


def test_folder_with_more_than_ten_behavior_notes_fails_once(repo: Path) -> None:
    folder = f"{KNOWLEDGE}/domains/area"
    notes(repo, 11)
    notes(repo, 10, folder=f"{KNOWLEDGE}/domains/other")
    [finding] = ckp.check(repo)
    assert finding.page == folder
    assert finding.where == "behavior notes"
    assert finding.problem == "the folder holds 11 behavior notes, more than 10"
    assert finding.render().startswith(f"ERROR {folder}: behavior notes: ")
    assert "Remove or merge notes" in finding.action


def test_note_limit_counts_only_behavior_notes(repo: Path) -> None:
    for folder in ("principles", "decisions", "topics"):
        for number in range(11):
            meta = valid_meta(discussion=DISCUSSION)
            del meta["supports"]
            write_page(repo, meta, page=f"{KNOWLEDGE}/{folder}/page-{number:02}.md")
    write_page(repo, principle_meta(), body=PRINCIPLE_BODY, page=PRINCIPLE)
    notes(repo, 10)
    assert ckp.check(repo) == []


def test_files_mode_checks_the_note_limit_of_a_changed_page(repo: Path) -> None:
    notes(repo, 11)
    changed = f"{KNOWLEDGE}/domains/area/note-00.md"
    assert [f.page for f in ckp.check_files(repo, [changed])] == [
        f"{KNOWLEDGE}/domains/area"
    ]
    assert ckp.check_files(repo, ["src/app.py", PRINCIPLE]) == []


def warnings(repo: Path, files: list[str] | None = None) -> list[str]:
    found = ckp.check_backlinks(repo, files)
    assert all(finding.severity == "WARNING" for finding in found)
    return [f"{finding.page}: {finding.problem}" for finding in found]


def missing_link(note: str = PAGE) -> str:
    return (
        f"{PRINCIPLE}: the section does not link the behavior note {note}, which "
        "supports this principle"
    )


@pytest.mark.parametrize(
    "link",
    [
        "[The claim](../domains/area/claim.md)",
        "- [The claim](./../domains/area/claim.md#statement) upholds it.",
        'See [the claim](<../domains/area/claim.md> "The claim").',
        "[The claim](../domains/area/../area/claim.md)",
        "### Cases\n\n[The claim](../domains/area/claim.md)",
    ],
)
def test_principle_that_links_its_note_raises_no_warning(repo: Path, link: str) -> None:
    write_page(repo, principle_meta(), body=f"{BODY}{UPHELD}{link}\n", page=PRINCIPLE)
    write_page(repo, valid_meta())
    assert ckp.check_backlinks(repo) == []


@pytest.mark.parametrize(
    "body",
    [
        BODY,
        f"{BODY}{UPHELD}No link here.\n",
        BODY.replace("A reason.", "[The claim](../domains/area/claim.md)") + UPHELD,
        f"{BODY}{UPHELD}<!-- [The claim](../domains/area/claim.md) -->\n",
        f"{BODY}{UPHELD}```\n[The claim](../domains/area/claim.md)\n```\n",
        f"{BODY}{UPHELD}[The claim](/developer-docs/knowledge/domains/area/claim)\n",
        f"{BODY}{UPHELD}[Another](../domains/area/other.md)\n",
        f"{BODY}{UPHELD}### Where the code upholds it\n\n"
        "## Exceptions\n\n[The claim](../domains/area/claim.md)\n",
        f"{BODY}{UPHELD}# Appendix\n\n[The claim](../domains/area/claim.md)\n",
        f"{BODY}\n# Where the code upholds it\n\n"
        "[The claim](../domains/area/claim.md)\n",
        f"{BODY}{UPHELD}See `[x](../domains/area/claim.md)`.\n",
        f"{BODY}{UPHELD}See ``[x](../domains/area/claim.md)``.\n",
    ],
)
def test_principle_that_does_not_link_its_note_warns(repo: Path, body: str) -> None:
    write_page(repo, principle_meta(), body=body, page=PRINCIPLE)
    write_page(repo, valid_meta())
    assert warnings(repo) == [missing_link()]
    assert ckp.check(repo) == []
    [finding] = ckp.check_backlinks(repo)
    assert finding.where == "section ## Where the code upholds it"
    assert finding.render().startswith(f"WARNING {PRINCIPLE}: section ## ")
    assert "pull request of its own" in finding.action
    assert "does not edit a principle on its own" in finding.action


def test_only_behavior_notes_are_linked_back(repo: Path) -> None:
    write_page(repo, principle_meta(), body=BODY, page=PRINCIPLE)
    write_page(repo, valid_meta(status="under-discussion", supports=[PRINCIPLE]))
    write_page(
        repo,
        valid_meta(supports=[PRINCIPLE]),
        page=f"{KNOWLEDGE}/decisions/choice.md",
    )
    assert ckp.check_backlinks(repo) == []


@pytest.mark.parametrize(
    "extra",
    [
        f"{KNOWLEDGE}/principles/gone.md",
        f"{KNOWLEDGE}/domains/area/other.md",
        "/abs/rule.md",
        1,
    ],
)
def test_only_existing_principles_are_checked_for_the_link(
    repo: Path, extra: Any
) -> None:
    write_page(repo, valid_meta(), page=f"{KNOWLEDGE}/domains/area/other.md")
    write_page(
        repo,
        principle_meta(),
        body=f"{PRINCIPLE_BODY}[Other](../domains/area/other.md)\n",
        page=PRINCIPLE,
    )
    write_page(repo, valid_meta(supports=[PRINCIPLE, extra]))
    assert ckp.check_backlinks(repo) == []


def test_each_missing_link_warns_once(repo: Path) -> None:
    other = f"{KNOWLEDGE}/domains/area/other.md"
    write_page(repo, valid_meta())
    write_page(repo, valid_meta(supports=[PRINCIPLE, f"./{PRINCIPLE}"]), page=other)
    assert warnings(repo) == [missing_link(other)]


def test_files_mode_warns_only_about_a_changed_note_or_principle(repo: Path) -> None:
    other = f"{KNOWLEDGE}/domains/area/other.md"
    write_page(repo, valid_meta())
    write_page(repo, valid_meta(), page=other)
    assert warnings(repo, [other]) == [missing_link(other)]
    assert warnings(repo, [f"./{PRINCIPLE}"]) == [missing_link(other)]
    assert warnings(repo, [PAGE, "src/app.py"]) == []


def test_a_warning_is_printed_but_does_not_fail(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_page(repo, principle_meta(), body=BODY, page=PRINCIPLE)
    write_page(repo, valid_meta())
    assert ckp.main(["--root", str(repo)]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith(f"WARNING {PRINCIPLE}: ")
    assert out[1] == "knowledge pages: 2 claim pages, 0 exempt; 0 errors, 1 warnings"


def test_files_mode_prints_no_warning(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_page(repo, principle_meta(), body=BODY, page=PRINCIPLE)
    write_page(repo, valid_meta())
    assert ckp.main(["--root", str(repo), "--", PAGE, PRINCIPLE]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "knowledge pages: 2 files; 0 errors"
    ]


def test_changed_warns_about_the_changed_notes_and_principles(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    other = f"{KNOWLEDGE}/domains/area/other.md"
    write_page(repo, principle_meta(), body=BODY, page=PRINCIPLE)
    write_page(repo, valid_meta())
    write_page(repo, valid_meta(), page=other)

    def changed(*files: str) -> list[str]:
        assert ckp.main(["--root", str(repo), "--changed", "--", *files]) == 0
        return capsys.readouterr().out.splitlines()

    note_warning = f"WARNING {PRINCIPLE}: section ## Where the code upholds it: "
    note_warning += f"the section does not link the behavior note {other}, which "
    note_warning += "supports this principle. "
    [line] = changed(other)
    assert line.startswith(note_warning)
    assert len(changed(PRINCIPLE)) == 2
    lines = changed("src/app.py", other)
    assert lines[1:4] == [
        "src/app.py",
        f"  {PAGE} (module_function)",
        f"  {other} (module_function)",
    ]
    assert lines[4].startswith(note_warning)
    assert len(lines) == 5
    assert changed("src/app.py", PAGE)[-1].startswith(f"WARNING {PRINCIPLE}: ")
