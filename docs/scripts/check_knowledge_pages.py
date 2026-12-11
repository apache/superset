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
"""Check the structure of the architectural knowledge pages.

Every *.md and *.mdx file under docs/developer_docs/knowledge/ is a claim
page, except the orientation pages that SIP-249 section 2.1 places outside the
page format: any index page, the glossary, core, and architecture pages at the
root of that folder, and every page under its guidelines/ and workflows/
folders. The check decides by path only, and either suffix counts. A claim
page under principles/ is a principle. A claim page with status implemented
is a behavior note, unless it is a principle or sits under decisions/ or
topics/, which hold records of another kind.

A claim page must have:

- YAML front matter between two --- lines, with a non-empty title, a status
  (implemented, accepted, strategic-direction, under-discussion, or
  superseded), a non-empty scope list of strings, and a non-empty evidence
  list. A superseded page names its replacement in superseded_by, the
  repository-relative path of another claim page. No other page sets
  superseded_by.
- On a behavior note, a non-empty supports list. Each entry is the
  repository-relative path of an existing principle. No other page sets
  supports.
- On a principle, and on any page with status accepted, a discussion field
  holding the URL of the public discussion of the claim. The URL starts with
  http:// or https:// and is never fetched.
- Exactly one "## Statement" and one "## Rationale" heading. A heading counts
  only in this form: at the start of a line, "##", one or more spaces, the
  word, and nothing after it but spaces. Closing hashes ("## Statement ##")
  and indented headings do not count, and neither does a heading inside a
  code fence or an HTML comment.
- Evidence entries with exactly one of path or url, plus an optional symbol
  and revision on a path entry. A url starts with http:// or https:// and is
  never fetched. A path is written from the repository root in normal form:
  no leading ./ or /, no .. parts, no // or /./, and no trailing /.
- A path entry without a revision names a file that exists in the working
  tree, and its symbol, if any, resolves in that file. A revision is a full
  40-character commit hash. An entry that pins one records where the code
  was, so its path and symbol are not checked, and git is never called.

No folder holds more than 10 behavior notes.

A principle links the behavior notes that uphold it, with relative Markdown
links in its "## Where the code upholds it" section, which ends at the next
heading of level 1 or 2. Only an inline link counts, and not one inside a
code span, a code fence, or an HTML comment. When a behavior note names a
principle in supports and that section does not link the note's file, the
script prints a warning, when it runs with no FILE arguments or with
--changed. A warning never makes the script fail.

The symbol rule. A symbol is one or more identifiers joined by dots.

- A single name resolves when the file declares it anywhere except as a class
  member. In Python that is a def, async def, class, or an assignment or
  annotated assignment to a plain name whose nearest enclosing scope is the
  module or a function. In TypeScript and JavaScript it is the name written
  right after one of the keywords function, class, interface, type, enum,
  namespace, const, let, or var, at any depth, so a named function or class
  expression counts too. In a declaration of several names, such as
  "const a = 1, b = 2", only the first counts, and a name bound by
  destructuring never counts.
- Outer.member resolves when Outer resolves as above and member is declared
  directly in the body of Outer. Each further part repeats the step: in
  A.B.C, C is declared directly in the body of B. In Python the body is a
  class body, and its members are the def, class, and plain-name assignment
  statements written directly in it. In TypeScript the body is that of a
  class, interface, or enum, or of the object literal assigned to Outer; its
  members are methods, properties, accessors, enum members, object keys, and
  an interface's construct signature, named new. From the second part on, a
  member annotated with an object type ({ ... }) also has that type as its
  body.
- Inherited members, imports, re-exports, attributes assigned outside the
  body (Outer.member = ..., self.member = ...), and declarations nested
  deeper, such as a local inside a method, never count.
- When a name is declared more than once, any declaration that satisfies the
  rest of the path counts.

The TypeScript half reads formatted code line by line, without a parser. It
relies on oxfmt formatting: the members of a body sit one indentation step
deeper than the line that opens the body, and the body ends at the first
non-blank line indented no deeper than that line.

Run with no FILE arguments, the script checks every claim page. Given FILE
arguments, as the pre-commit hook passes them, it checks only what those
files touch:

- a claim page among them is checked in full, and so is the number of
  behavior notes in its folder;
- a Python file among them is checked against each entry, in any claim page,
  that cites it without a revision: each cited symbol must still resolve;
- any other file is ignored. A TypeScript file is not checked this way, so a
  rename in a change that touches only TypeScript code is found only when the
  citing page is checked in full.

Pre-commit passes only files that exist, so a cited file or a supported
principle that is deleted or moved is found only by a run that checks the
citing page in full. This mode prints errors only.

With --changed FILE..., the script instead lists the claim pages whose
evidence cites one of the files without a pinned revision, so a contributor
can check that those pages still hold, and prints the missing-link warning
for each behavior note or principle among the files. That mode always exits
0, so the advisory pre-commit hook runs it and shows its output.
"""

from __future__ import annotations

import argparse
import ast
import posixpath
import re
import sys
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path, PurePosixPath
from typing import Callable, Iterable, Iterator, Protocol, Sequence

import yaml

KNOWLEDGE_DIR = PurePosixPath("docs/developer_docs/knowledge")
# Orientation pages outside the page format (SIP-249, section 2.1): these
# pages at the root of KNOWLEDGE_DIR, named without their .md or .mdx suffix,
# the folders under it, and an index page anywhere.
ORIENTATION_FILES = ("glossary", "core", "architecture")
ORIENTATION_DIRS = ("guidelines", "workflows")
PRINCIPLES_DIR = KNOWLEDGE_DIR / "principles"
# Records that are neither principles nor behavior notes (SIP-249, section 2.1).
RECORD_DIRS = (KNOWLEDGE_DIR / "decisions", KNOWLEDGE_DIR / "topics")
NOTE_LIMIT = 10
STATUSES = (
    "implemented",
    "accepted",
    "strategic-direction",
    "under-discussion",
    "superseded",
)
ENTRY_KEYS = ("path", "url", "symbol", "revision")
REQUIRED_HEADINGS = ("Statement", "Rationale")
UPHELD_HEADING = "Where the code upholds it"
SYMBOL_RULE = "the symbol rule in python docs/scripts/check_knowledge_pages.py --help"
FORMAT_GUIDE = f"{KNOWLEDGE_DIR}/index.md"

_REVISION = re.compile(r"[0-9a-f]{40}")


@dataclass(frozen=True)
class Finding:
    """One problem in one knowledge page or folder, with what to do about it."""

    page: str
    where: str
    problem: str
    action: str
    severity: str = "ERROR"

    def render(self) -> str:
        """Return the one-line form printed by the command line."""
        return (
            f"{self.severity} {self.page}: {self.where}: {self.problem}. {self.action}."
        )


@dataclass(frozen=True)
class Evidence:
    """A well-formed evidence entry of a claim page."""

    index: int
    path: str | None
    url: str | None
    symbol: str | None
    revision: str | None

    @property
    def label(self) -> str:
        """Name the entry the way findings refer to it."""
        return _entry_label(
            self.index,
            {
                "path": self.path,
                "url": self.url,
                "symbol": self.symbol,
                "revision": self.revision,
            },
        )


@dataclass(frozen=True)
class Pages:
    """The knowledge pages of a repository, as repository-relative paths."""

    claims: tuple[str, ...]
    exempt: tuple[str, ...]


def find_pages(root: Path) -> Pages:
    """Split the pages under the knowledge folder into claim and orientation pages."""
    base = root / KNOWLEDGE_DIR
    claims: list[str] = []
    exempt: list[str] = []
    if base.is_dir():
        for path in sorted(base.rglob("*")):
            if path.suffix not in (".md", ".mdx") or not path.is_file():
                continue
            relative = path.relative_to(base).as_posix()
            target = exempt if _is_exempt(relative) else claims
            target.append(path.relative_to(root).as_posix())
    return Pages(tuple(claims), tuple(exempt))


def _is_exempt(relative_to_knowledge: str) -> bool:
    path = PurePosixPath(relative_to_knowledge)
    return (
        path.stem == "index"
        or (len(path.parts) == 1 and path.stem in ORIENTATION_FILES)
        or path.parts[0] in ORIENTATION_DIRS
    )


def resolve_python(source: str, parts: Sequence[str]) -> bool:
    """Tell whether the Python source declares the dotted symbol."""
    candidates = _python_index(source).get(parts[0], [])
    for part in parts[1:]:
        candidates = [
            member
            for node in candidates
            if isinstance(node, ast.ClassDef)
            for name, member in _python_class_members(node)
            if name == part
        ]
    return bool(candidates)


@lru_cache(maxsize=16)
def _python_index(source: str) -> dict[str, list[ast.AST]]:
    """Map each name declared outside a class body to its declarations."""
    index: dict[str, list[ast.AST]] = {}
    for name, node in _python_declarations(ast.parse(source)):
        index.setdefault(name, []).append(node)
    return index


def _python_declarations(tree: ast.Module) -> Iterator[tuple[str, ast.AST]]:
    stack: list[tuple[ast.AST, bool]] = [(tree, False)]
    while stack:
        node, in_class = stack.pop()
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.expr):
                continue
            if not in_class:
                yield from _python_names(child)
            if isinstance(child, ast.ClassDef):
                stack.append((child, True))
            elif isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                stack.append((child, False))
            else:
                stack.append((child, in_class))


def _python_class_members(node: ast.ClassDef) -> Iterator[tuple[str, ast.AST]]:
    for statement in node.body:
        yield from _python_names(statement)


def _python_names(node: ast.AST) -> Iterator[tuple[str, ast.AST]]:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        yield node.name, node
    elif isinstance(node, ast.Assign):
        for target in node.targets:
            if isinstance(target, ast.Name):
                yield target.id, node
    elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
        yield node.target.id, node


_TS_DECLARATION = re.compile(
    r"(?<![\w$.#])(?P<kw>function|class|interface|enum|namespace|type|const|let|var)"
    r"(?:\s*\*\s*|\s+)(?!enum\b)(?P<name>[A-Za-z_$][\w$]*)(?![\w$])"
)
_TS_TYPE_ALIAS_TAIL = re.compile(r"\s*(?:<|=|$)")
_TS_MEMBER = re.compile(
    r"(?:@[\w$.]+(?:\([^)]*\))?\s+)*"
    r"(?:(?:public|private|protected|static|readonly|abstract|override|declare"
    r"|async|accessor|get|set)\s+)*"
    r"\*?\s*"
    r"(?:(?P<quote>['\"])(?P<quoted>[\w$]+)(?P=quote)|(?P<name>#?[A-Za-z_$][\w$]*))"
    r"\s*[?!]?\s*(?=[:(,;=<]|$)"
)
_SCAN_LINES = 60

Position = tuple[int, int]


class _TypeScriptSource:
    """A TypeScript or JavaScript file, with comments and string text blanked."""

    def __init__(self, text: str) -> None:
        self.lines = text.splitlines()
        self.masked, self.opaque = _mask(self.lines)

    def declarations(self, name: str) -> Iterator[tuple[str, Position]]:
        """Yield the keyword and the end of the name of each declaration."""
        for number, line in enumerate(self.masked):
            if self.opaque[number]:
                continue
            for match in _TS_DECLARATION.finditer(line):
                if match["name"] != name:
                    continue
                if match["kw"] == "type" and not _TS_TYPE_ALIAS_TAIL.match(
                    line, match.end()
                ):
                    continue
                yield match["kw"], (number, match.end())

    def container_body(self, keyword: str, at: Position) -> Position | None:
        """Find the opening brace of the body that a declaration names."""
        if keyword in ("class", "interface", "enum"):
            return self._header_body(at)
        if keyword in ("const", "let", "var"):
            return self.value_body(at, allow_type_literal=False)
        return None

    def members(self, header: int, brace: Position) -> Iterator[tuple[str, Position]]:
        """Yield each member declared directly in the body opened at brace.

        A brace alone on its line opens the body at that line's indentation;
        a brace that ends a header line opens it at the indentation of the
        header's first line.
        """
        number, column = brace
        if (close := self._inline_close(brace)) is not None:
            for start, end in self._split_items(number, column + 1, close):
                yield from self._member(number, start, end)
            return
        opening = number if self.masked[number].strip() == "{" else header
        base = _indent(self.lines[opening])
        body: list[int] = []
        for following in range(number + 1, len(self.lines)):
            if self.opaque[following] or not self.masked[following].strip():
                continue
            if _indent(self.lines[following]) <= base:
                break
            body.append(following)
        if not body:
            return
        unit = min(_indent(self.lines[line]) for line in body)
        for line in body:
            if _indent(self.lines[line]) == unit:
                yield from self._member(line, unit, len(self.lines[line]))

    def value_body(self, at: Position, allow_type_literal: bool) -> Position | None:
        """Find the object literal (or type literal) that follows a name."""
        chars = self._chars(at)
        current = next(chars, None)
        if current is not None and current[2] == "!":
            current = next(chars, None)
        if current is None:
            return None
        if self._is_assignment(current):
            return self._initializer(current)
        if current[2] != ":":
            return None
        first = next(chars, None)
        if first is None:
            return None
        if first[2] == "{":
            return self._braced_annotation(first, allow_type_literal)
        for item in self._top_level(_chain(first, chars)):
            if self._is_assignment(item):
                return self._initializer(item)
            if item[2] in ",;":
                return None
        return None

    def _braced_annotation(
        self, brace: tuple[int, int, str], allow_type_literal: bool
    ) -> Position | None:
        close = self._matching_brace(brace)
        after = None if close is None else next(self._chars(close), None)
        if after is not None and self._is_assignment(after):
            return self._initializer(after)
        return (brace[0], brace[1]) if allow_type_literal else None

    def _header_body(self, at: Position) -> Position | None:
        for number, column, char in self._top_level(self._chars(at)):
            if char == "{":
                return number, column
            if char == ";":
                return None
        return None

    def _top_level(
        self, scan: Iterator[tuple[int, int, str]]
    ) -> Iterator[tuple[int, int, str]]:
        """Yield the characters outside brackets, reading => as one token."""
        depth = 0
        for number, column, char in scan:
            if char == "=" and self._next_char(number, column) == ">":
                next(scan, None)
                continue
            if depth == 0:
                yield number, column, char
            if char in "([{<":
                depth += 1
            elif char in ")]}>":
                depth -= 1
                if depth < 0:
                    return

    def _initializer(self, equals: tuple[int, int, str]) -> Position | None:
        value = next(self._chars((equals[0], equals[1] + 1)), None)
        if value is None or value[2] != "{":
            return None
        return value[0], value[1]

    def _is_assignment(self, at: tuple[int, int, str]) -> bool:
        number, column, char = at
        before = self.masked[number][column - 1] if column else ""
        return (
            char == "="
            and before not in ("=", "!", "<", ">")
            and self._next_char(number, column) not in ("=", ">")
        )

    def _next_char(self, number: int, column: int) -> str:
        line = self.masked[number]
        return line[column + 1] if column + 1 < len(line) else ""

    def _chars(self, at: Position) -> Iterator[tuple[int, int, str]]:
        number, column = at
        for current in range(number, min(len(self.masked), number + _SCAN_LINES)):
            line = self.masked[current]
            for index in range(column if current == number else 0, len(line)):
                if not line[index].isspace():
                    yield current, index, line[index]

    def _matching_brace(self, brace: tuple[int, int, str]) -> Position | None:
        depth = 0
        for number, column, char in self._chars((brace[0], brace[1])):
            if char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    return number, column + 1
        return None

    def _inline_close(self, brace: Position) -> int | None:
        number, column = brace
        line = self.masked[number]
        depth = 0
        for index in range(column, len(line)):
            if line[index] == "{":
                depth += 1
            elif line[index] == "}":
                depth -= 1
                if depth == 0:
                    return index
        return None

    def _split_items(self, number: int, start: int, end: int) -> Iterator[Position]:
        line = self.masked[number]
        depth = 0
        item = start
        for index in range(start, end):
            char = line[index]
            if char in "([{":
                depth += 1
            elif char in ")]}":
                depth -= 1
            elif char in ",;" and depth == 0:
                yield item, index
                item = index + 1
        yield item, end

    def _member(
        self, number: int, start: int, end: int
    ) -> Iterator[tuple[str, Position]]:
        text = self.lines[number][:end]
        offset = start + len(text[start:]) - len(text[start:].lstrip())
        if not self.masked[number][offset:end].strip():
            return
        if (match := _TS_MEMBER.match(text, offset)) is not None:
            yield match["quoted"] or match["name"], (number, match.end())


def _chain(
    first: tuple[int, int, str], rest: Iterator[tuple[int, int, str]]
) -> Iterator[tuple[int, int, str]]:
    yield first
    yield from rest


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


def _mask(lines: list[str]) -> tuple[list[str], list[bool]]:
    """Blank comments and string text, and flag lines that start inside them."""
    masker = _Masker()
    masked: list[str] = []
    opaque: list[bool] = []
    for line in lines:
        opaque.append(masker.block or masker.template)
        masked.append(masker.line(line))
    return masked, opaque


class _Masker:
    """Carry comment and template literal state from one line to the next."""

    def __init__(self) -> None:
        self.block = False
        self.template = False
        self.quote = ""
        self.template_braces: list[int] = []

    def line(self, line: str) -> str:
        """Return the line with comments and string text blanked."""
        out = list(line)
        self.quote = ""
        index = 0
        while index < len(line):
            if self.block:
                index = self._comment(line, out, index)
            elif self.template or self.quote:
                index = self._text(line, out, index)
            else:
                index = self._code(line, out, index)
        return "".join(out)

    def _comment(self, line: str, out: list[str], index: int) -> int:
        out[index] = " "
        if line.startswith("*/", index):
            out[index + 1] = " "
            self.block = False
            return index + 2
        return index + 1

    def _text(self, line: str, out: list[str], index: int) -> int:
        char = line[index]
        if char == "\\":
            out[index : index + 2] = " " * len(line[index : index + 2])
            return index + 2
        if char == ("`" if self.template else self.quote):
            self.template = False
            self.quote = ""
        elif self.template and line.startswith("${", index):
            self.template_braces.append(0)
            self.template = False
            return index + 2
        else:
            out[index] = " "
        return index + 1

    def _code(self, line: str, out: list[str], index: int) -> int:
        char = line[index]
        if line.startswith("//", index):
            out[index:] = " " * (len(line) - index)
            return len(line)
        if line.startswith("/*", index):
            self.block = True
            return self._comment(line, out, index)
        if char == "\\":
            return index + 2
        if char == "/" and (end := _regex_end(line, out, index)) is not None:
            out[index + 1 : end - 1] = " " * (end - index - 2)
            return end
        if char in "'\"":
            self.quote = char
        elif char == "`":
            self.template = True
        elif char in "{}" and self.template_braces:
            self._template_brace(char)
        return index + 1

    def _template_brace(self, char: str) -> None:
        if char == "{":
            self.template_braces[-1] += 1
        elif self.template_braces[-1]:
            self.template_braces[-1] -= 1
        else:
            self.template_braces.pop()
            self.template = True


_REGEX_AFTER_WORD = re.compile(
    r"(?<![\w$.])(?:return|typeof|case|in|of|void|yield|await|delete|throw|else)$"
)


def _regex_end(line: str, out: list[str], index: int) -> int | None:
    """Return the end of the regex literal that starts at index, if one does."""
    before = "".join(out[:index]).rstrip()
    if (
        before
        and before[-1] not in "(,=:[!&|?{};+-*%<>~^"
        and not (_REGEX_AFTER_WORD.search(before))
    ):
        return None
    in_class = False
    position = index + 1
    while position < len(line):
        char = line[position]
        if char == "\\":
            position += 2
            continue
        if char == "/" and not in_class:
            return position + 1
        if char == "[":
            in_class = True
        elif char == "]":
            in_class = False
        position += 1
    return None


@lru_cache(maxsize=16)
def _typescript_source(text: str) -> _TypeScriptSource:
    return _TypeScriptSource(text)


def resolve_typescript(source: str, parts: Sequence[str]) -> bool:
    """Tell whether the TypeScript or JavaScript source declares the symbol."""
    code = _typescript_source(source)
    declarations = list(code.declarations(parts[0]))
    if len(parts) == 1:
        return bool(declarations)

    def walk(header: int, brace: Position, rest: Sequence[str]) -> bool:
        for name, end in code.members(header, brace):
            if name != rest[0]:
                continue
            if len(rest) == 1:
                return True
            nested = code.value_body(end, allow_type_literal=True)
            if nested is not None and walk(end[0], nested, rest[1:]):
                return True
        return False

    for keyword, end in declarations:
        body = code.container_body(keyword, end)
        if body is not None and walk(end[0], body, parts[1:]):
            return True
    return False


Resolver = Callable[[str, Sequence[str]], bool]

RESOLVERS: dict[str, Resolver] = {
    ".py": resolve_python,
    ".ts": resolve_typescript,
    ".tsx": resolve_typescript,
    ".js": resolve_typescript,
    ".jsx": resolve_typescript,
    ".mjs": resolve_typescript,
    ".cjs": resolve_typescript,
}

_SYMBOL = re.compile(r"[A-Za-z_$][\w$]*(?:\.#?[A-Za-z_$][\w$]*)*")


def check(root: Path) -> list[Finding]:
    """Check every claim page under root and return the findings."""
    pages = find_pages(root)
    findings: list[Finding] = []
    for page in pages.claims:
        findings.extend(_check_page(root, page, pages))
    findings.extend(_check_note_limit(root, pages, _folders(pages.claims)))
    return findings


def check_files(root: Path, files: Iterable[str]) -> list[Finding]:
    """Check what the given changed files touch, and return the findings.

    A claim page among the files is checked in full, and so is the number of
    behavior notes in its folder. A Python file among them
    is checked against every entry that cites it without a revision, in the
    claim pages that are not checked in full. Other files are ignored, and so
    is a page that cannot be read while only its citations are checked.
    """
    pages = find_pages(root)
    names = {_normalize(root, file) for file in files}
    changed = [page for page in pages.claims if page in names]
    findings: list[Finding] = []
    for page in changed:
        findings.extend(_check_page(root, page, pages))
    findings.extend(_check_note_limit(root, pages, _folders(changed)))
    python = {name for name in names if PurePosixPath(name).suffix == ".py"}
    if python:
        for page in pages.claims:
            if page not in changed:
                findings.extend(_check_citations(root, page, python))
    return findings


def _check_page(root: Path, page: str, pages: Pages) -> list[Finding]:
    findings: list[Finding] = []

    def add(where: str, problem: str, action: str) -> None:
        findings.append(Finding(page, where, problem, action))

    try:
        text = (root / page).read_text(encoding="utf-8")
    except UnicodeDecodeError as error:
        add(
            "file",
            f"the page is not valid UTF-8 (byte {error.start})",
            "Save the page as UTF-8",
        )
        return findings
    meta, body, problem = _split_front_matter(text)
    if problem is not None:
        add("front matter", *problem)
    _check_headings(body, add)
    if meta is None:
        return findings
    _check_title_and_scope(meta, add)
    _check_status(meta, page, pages, add)
    _check_supports(meta, page, pages, add)
    _check_discussion(meta, page, add)
    for entry in _check_evidence_list(meta.get("evidence"), add):
        _check_entry(root, entry, add)
    return findings


def _check_citations(root: Path, page: str, files: set[str]) -> list[Finding]:
    findings: list[Finding] = []

    def add(where: str, problem: str, action: str) -> None:
        findings.append(Finding(page, where, problem, action))

    for index, raw in _evidence_items(root / page):
        if raw.get("path") not in files or "revision" in raw:
            continue
        entry = _parse_entry(index, raw, _ignore)
        if entry is not None:
            _check_entry(root, entry, add)
    return findings


class Add(Protocol):
    """Record a finding for the page being checked."""

    def __call__(self, where: str, problem: str, action: str) -> None: ...


def _ignore(where: str, problem: str, action: str) -> None:
    """Drop a finding about a page that is outside what is being checked."""


Problem = tuple[str, str]


def _split_front_matter(
    text: str,
) -> tuple[dict[str, object] | None, str, Problem | None]:
    """Split a page into its front matter fields, its body, and any problem.

    A problem is the sentence that describes it and the action that fixes it.
    """
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return (
            None,
            text,
            (
                "the page has no front matter",
                "Start the page with a --- line, the fields title, status, scope, "
                f"and evidence in YAML, and a closing --- line, as {FORMAT_GUIDE} "
                "describes",
            ),
        )
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    except StopIteration:
        return (
            None,
            "\n".join(lines[1:]),
            (
                "the front matter has no closing --- line",
                "Add a --- line after the last front matter field",
            ),
        )
    body = "\n".join(lines[end + 1 :])
    try:
        meta = yaml.safe_load("\n".join(lines[1:end]))
    except yaml.YAMLError as error:
        return None, body, _yaml_problem(error)
    if not isinstance(meta, dict):
        return (
            None,
            body,
            (
                "the front matter is not a mapping of fields",
                f"Write the front matter as YAML fields, one name: value per line, "
                f"as {FORMAT_GUIDE} describes",
            ),
        )
    return {str(key): value for key, value in meta.items()}, body, None


def _yaml_problem(error: yaml.YAMLError) -> Problem:
    """Describe a YAML error with its position in the page, not in the YAML."""
    reason = getattr(error, "problem", None) or type(error).__name__
    mark = getattr(error, "problem_mark", None)
    # The YAML starts on the second line of the page, after the opening ---.
    at = "" if mark is None else f" at line {mark.line + 2}, column {mark.column + 1}"
    return (
        f"the front matter is not valid YAML: {reason}{at}",
        "Fix the YAML there, for example by closing a bracket or quoting a value "
        "that contains a colon",
    )


def _check_headings(body: str, add: Add) -> None:
    counts = dict.fromkeys(REQUIRED_HEADINGS, 0)
    for line in _visible_lines(body):
        heading = re.fullmatch(r"##\s+(\S.*?)\s*", line)
        if heading is not None and heading[1] in counts:
            counts[heading[1]] += 1
    purposes = {
        "Statement": "says what the page claims",
        "Rationale": "says why the claim matters to someone changing the code",
    }
    for name, count in counts.items():
        if count == 0:
            add(
                f"heading ## {name}",
                f"the page has no ## {name} heading",
                f"Add a ## {name} section that {purposes[name]}",
            )
        elif count > 1:
            add(
                f"heading ## {name}",
                f"the page has {count} ## {name} headings",
                f"Keep one ## {name} section and merge the others into it",
            )


def _visible_lines(body: str) -> Iterator[str]:
    """Yield each line outside code fences, with its HTML comments removed."""
    fence = ""
    in_comment = False
    for line in body.splitlines():
        if not in_comment:
            marker = re.match(r" {0,3}(`{3,}|~{3,})", line)
            if marker is not None:
                if not fence:
                    fence = marker[1]
                elif marker[1][0] == fence[0] and len(marker[1]) >= len(fence):
                    fence = ""
                continue
            if fence:
                continue
        visible, in_comment = _strip_comments(line, in_comment)
        yield visible


def _strip_comments(line: str, in_comment: bool) -> tuple[str, bool]:
    """Remove the HTML comment text from a line; tell whether one stays open."""
    kept: list[str] = []
    rest = line
    while rest:
        if in_comment:
            end = rest.find("-->")
            if end < 0:
                break
            rest, in_comment = rest[end + 3 :], False
        else:
            start = rest.find("<!--")
            if start < 0:
                kept.append(rest)
                break
            kept.append(rest[:start])
            rest, in_comment = rest[start + 4 :], True
    return "".join(kept), in_comment


def _check_title_and_scope(meta: dict[str, object], add: Add) -> None:
    title = meta.get("title")
    if not isinstance(title, str) or not title.strip():
        add(
            "front matter field title",
            "title is missing or empty" if not title else "title is not a string",
            "Write the claim in one line as the title",
        )
    scope = meta.get("scope")
    if (
        not isinstance(scope, list)
        or not scope
        or not all(isinstance(item, str) and item.strip() for item in scope)
    ):
        add(
            "front matter field scope",
            "scope is missing, empty, or not a list of non-empty strings",
            "List the areas and components the claim covers, one string per item",
        )


def _check_status(meta: dict[str, object], page: str, pages: Pages, add: Add) -> None:
    status = meta.get("status")
    if status not in STATUSES:
        add(
            "front matter field status",
            "status is missing"
            if status is None
            else f"status {status!r} is not valid",
            f"Set status to one of {', '.join(STATUSES)}",
        )
    where = "front matter field superseded_by"
    replacement = meta.get("superseded_by")
    if status != "superseded":
        if replacement is not None:
            add(
                where,
                "superseded_by is set on a page that is not superseded",
                "Remove superseded_by, or set status to superseded",
            )
        return
    action = "Set superseded_by to the repository-relative path of the claim page "
    action += "that replaces this one"
    if not isinstance(replacement, str) or not replacement.strip():
        add(where, "a superseded page must name the page that replaces it", action)
        return
    if not _is_relative(replacement):
        add(where, f"{replacement} is not a repository-relative path", action)
        return
    target = PurePosixPath(replacement).as_posix()
    if target == page:
        add(where, "superseded_by names the page itself", action)
    elif target in pages.exempt:
        add(where, f"{target} is an orientation page, not a claim page", action)
    elif target not in pages.claims:
        add(where, f"{target} is not a claim page under {KNOWLEDGE_DIR}", action)


def _is_principle(page: str) -> bool:
    return PurePosixPath(page).is_relative_to(PRINCIPLES_DIR)


def _is_behavior_note(page: str, status: object) -> bool:
    path = PurePosixPath(page)
    return (
        status == "implemented"
        and not _is_principle(page)
        and not any(path.is_relative_to(folder) for folder in RECORD_DIRS)
    )


def _check_supports(meta: dict[str, object], page: str, pages: Pages, add: Add) -> None:
    status = meta.get("status")
    if status not in STATUSES:
        return
    where = "front matter field supports"
    supports = meta.get("supports")
    if not _is_behavior_note(page, status):
        if "supports" in meta:
            add(
                where,
                "supports is set on a page that is not a behavior note",
                "Remove supports. Only a page with status implemented in a "
                "domain or area folder names the principles it supports",
            )
        return
    action = "List in supports the repository-relative path of each principle "
    action += f"under {PRINCIPLES_DIR} that the note upholds"
    missing = "a behavior note must name the principles it supports"
    if not isinstance(supports, list):
        add(where, missing if supports is None else "supports is not a list", action)
        return
    if not supports:
        add(where, missing, action)
        return
    _check_support_entries(supports, pages, add, where, action)


def _check_support_entries(
    supports: list[object], pages: Pages, add: Add, where: str, action: str
) -> None:
    for index, target in enumerate(supports, start=1):
        if not isinstance(target, str) or not target.strip():
            add(where, f"entry {index} is not a path", action)
        elif not _is_relative(target):
            add(where, f"{target} is not a repository-relative path", action)
        elif (principle := PurePosixPath(target).as_posix()) in pages.exempt:
            add(
                where,
                f"{principle} is an orientation page, not a principle",
                action,
            )
        elif principle not in pages.claims or not _is_principle(principle):
            add(where, f"{principle} is not a principle under {PRINCIPLES_DIR}", action)


def _check_discussion(meta: dict[str, object], page: str, add: Add) -> None:
    if _is_principle(page):
        kind = "a principle"
    elif meta.get("status") == "accepted":
        kind = "an accepted page"
    else:
        return
    where = "front matter field discussion"
    action = "Set discussion to the URL of the dev@ thread, GitHub Discussion, or "
    action += "SIP where the claim is discussed"
    discussion = meta.get("discussion")
    if discussion is None or discussion == "":
        add(where, f"{kind} must link its public discussion", action)
    elif not isinstance(discussion, str) or not discussion.startswith(
        ("http://", "https://")
    ):
        add(where, f"discussion {discussion} is not an http or https URL", action)


def _folders(pages: Iterable[str]) -> set[str]:
    return {PurePosixPath(page).parent.as_posix() for page in pages}


def _check_note_limit(root: Path, pages: Pages, folders: set[str]) -> list[Finding]:
    """Report each of the folders that holds more than NOTE_LIMIT behavior notes."""
    notes: dict[str, int] = {}
    for page in pages.claims:
        folder = PurePosixPath(page).parent.as_posix()
        if folder not in folders:
            continue
        meta = _front_matter(root / page)
        if meta is not None and _is_behavior_note(page, meta.get("status")):
            notes[folder] = notes.get(folder, 0) + 1
    return [
        Finding(
            folder,
            "behavior notes",
            f"the folder holds {count} behavior notes, more than {NOTE_LIMIT}",
            f"Remove or merge notes until it holds at most {NOTE_LIMIT}, as "
            f"{FORMAT_GUIDE} describes",
        )
        for folder, count in sorted(notes.items())
        if count > NOTE_LIMIT
    ]


def check_backlinks(root: Path, files: Iterable[str] | None = None) -> list[Finding]:
    """Warn about each principle that does not link a behavior note supporting it.

    With files, only the pairs whose note or principle is among them are
    checked. The findings are warnings, which never fail the check.
    """
    pages = find_pages(root)
    names = None if files is None else {_normalize(root, file) for file in files}
    upheld: dict[str, set[str]] = {}
    findings: list[Finding] = []
    for note, principle in _support_pairs(root, pages):
        if names is not None and note not in names and principle not in names:
            continue
        if principle not in upheld:
            upheld[principle] = _upheld_by(root, principle)
        if note in upheld[principle]:
            continue
        findings.append(
            Finding(
                principle,
                f"section ## {UPHELD_HEADING}",
                f"the section does not link the behavior note {note}, which "
                "supports this principle",
                "Link the note there in a pull request of its own, opened by a "
                "person: an agent does not edit a principle on its own",
                severity="WARNING",
            )
        )
    return findings


def _support_pairs(root: Path, pages: Pages) -> list[tuple[str, str]]:
    """Return each behavior note with each existing principle it supports."""
    pairs: list[tuple[str, str]] = []
    for note in pages.claims:
        meta = _front_matter(root / note)
        if meta is None or not _is_behavior_note(note, meta.get("status")):
            continue
        supports = meta.get("supports")
        for target in supports if isinstance(supports, list) else []:
            if not isinstance(target, str) or not _is_relative(target):
                continue
            principle = PurePosixPath(target).as_posix()
            pair = (note, principle)
            if _is_principle(principle) and principle in pages.claims:
                if pair not in pairs:
                    pairs.append(pair)
    return pairs


_LINK_TARGET = re.compile(r"\]\(\s*<?([^)\s>]+)")
_CODE_SPAN = re.compile(r"(`+).*?\1")


def _upheld_by(root: Path, principle: str) -> set[str]:
    """Return the pages that a principle's upholds section links, from the root.

    Each link target is resolved against the principle's folder with any
    #anchor removed, so only a relative link to a page's file can match it.
    """
    try:
        text = (root / principle).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return set()
    _, body, _ = _split_front_matter(text)
    folder = PurePosixPath(principle).parent.as_posix()
    linked: set[str] = set()
    inside = False
    for line in _visible_lines(body):
        heading = re.fullmatch(r"(##?)\s+(\S.*?)\s*", line)
        if heading is not None:
            inside = heading[1] == "##" and heading[2] == UPHELD_HEADING
            continue
        if not inside:
            continue
        for target in _LINK_TARGET.findall(_CODE_SPAN.sub("", line)):
            path = posixpath.join(folder, target.split("#", 1)[0])
            linked.add(posixpath.normpath(path))
    return linked


def _check_evidence_list(raw: object, add: Add) -> list[Evidence]:
    if not isinstance(raw, list) or not raw:
        add(
            "front matter field evidence",
            "evidence is missing, empty, or not a list",
            "List the code, tests, and public records the claim rests on, each "
            "entry with a path or a url",
        )
        return []
    entries = []
    for index, item in enumerate(raw, start=1):
        entry = _parse_entry(index, item, add)
        if entry is not None:
            entries.append(entry)
    return entries


def _parse_entry(index: int, raw: object, add: Add) -> Evidence | None:
    if not isinstance(raw, dict):
        add(
            f"evidence entry {index}",
            "the entry is not a mapping",
            "Write the entry as a mapping with a path or a url key",
        )
        return None
    problems = (
        _key_problems(raw)
        + _target_problems(raw)
        + _symbol_problems(raw)
        + _revision_problems(raw)
    )
    for problem, action in problems:
        add(_entry_label(index, raw), problem, action)
    if problems:
        return None
    return Evidence(
        index,
        path=raw.get("path"),
        url=raw.get("url"),
        symbol=raw.get("symbol"),
        revision=raw.get("revision"),
    )


Problems = list[Problem]


def _key_problems(raw: dict[object, object]) -> Problems:
    problems: Problems = []
    unknown = sorted(str(key) for key in raw if key not in ENTRY_KEYS)
    if unknown:
        problems.append(
            (
                f"the entry has unknown keys: {', '.join(unknown)}",
                "Use only path, url, symbol, and revision",
            )
        )
    for key in ENTRY_KEYS:
        if key in raw and not isinstance(raw[key], str):
            problems.append((f"{key} is not a string", f"Quote the {key} value"))
    return problems


def _target_problems(raw: dict[object, object]) -> Problems:
    path, url = raw.get("path"), raw.get("url")
    if path is not None and url is not None:
        return [("the entry has both path and url", "Split it into two entries")]
    if path is None and url is None:
        return [
            (
                "the entry has neither path nor url",
                "Add a repository-relative path or a public url",
            )
        ]
    if isinstance(path, str) and not _is_relative(path):
        return [
            (
                f"path {path} is not repository-relative",
                "Write the path from the repository root, without a leading / "
                "or .. parts",
            )
        ]
    if isinstance(path, str) and (normal := _normal_form(path)) != path:
        return [(f"path {path} is not in normal form", f"Write it as {normal}")]
    if not isinstance(url, str):
        return []
    problems: Problems = []
    if not url.startswith(("http://", "https://")):
        problems.append(
            (f"url {url} is not an http or https URL", "Cite a public web address")
        )
    for key in ("symbol", "revision"):
        if key in raw:
            problems.append(
                (
                    f"a url entry cannot carry a {key}",
                    f"Drop the {key}, or cite the file with a path",
                )
            )
    return problems


def _symbol_problems(raw: dict[object, object]) -> Problems:
    symbol = raw.get("symbol")
    if not isinstance(symbol, str) or _SYMBOL.fullmatch(symbol):
        return []
    return [
        (
            f"symbol {symbol} is not identifiers joined by dots",
            f"Write it as Name or Outer.member, following {SYMBOL_RULE}",
        )
    ]


def _revision_problems(raw: dict[object, object]) -> Problems:
    revision = raw.get("revision")
    if "url" in raw or not isinstance(revision, str) or _REVISION.fullmatch(revision):
        return []
    return [
        (
            f"revision {revision} is not a full 40-character commit hash",
            "Pin the full lowercase hash that git rev-parse prints for the commit",
        )
    ]


def _check_entry(root: Path, entry: Evidence, add: Add) -> None:
    if entry.path is None or entry.revision is not None:
        return
    file = root / entry.path
    if not file.exists():
        add(
            entry.label,
            f"path {entry.path} does not exist in the working tree",
            "If the code moved, point the path at its new file and check that "
            "the page still holds. If it was deleted, update the page or remove "
            "the entry, or pin the full hash of a commit where the file exists",
        )
        return
    if not file.is_file():
        add(
            entry.label,
            f"path {entry.path} is not a file",
            "Cite the file in it that holds the evidence",
        )
        return
    if entry.symbol is not None:
        source = file.read_text(encoding="utf-8", errors="replace")
        _check_symbol(entry, entry.symbol, source, add)


def _check_symbol(entry: Evidence, symbol: str, source: str, add: Add) -> None:
    path = entry.path or ""
    suffix = PurePosixPath(path).suffix
    resolver = RESOLVERS.get(suffix)
    if resolver is None:
        add(
            entry.label,
            f"cannot resolve symbols in {suffix or 'suffix-less'} files",
            "Cite a .py or .ts file, or drop the symbol",
        )
        return
    try:
        found = resolver(source, symbol.split("."))
    except (SyntaxError, ValueError) as error:
        add(
            entry.label,
            f"{path} does not parse as Python ({error})",
            "Fix the file, or cite another one",
        )
        return
    if found:
        return
    add(
        entry.label,
        f"symbol {symbol} is not declared in {path}",
        "If the code was renamed or moved, update the symbol and check that the "
        f"page still holds. Otherwise correct it under {SYMBOL_RULE}",
    )


def _entry_label(index: int, raw: dict[object, object]) -> str:
    details = ", ".join(
        f"{key} {raw[key]}" for key in ENTRY_KEYS if raw.get(key) is not None
    )
    return f"evidence entry {index}" + (f" ({details})" if details else "")


def _is_relative(path: str) -> bool:
    pure = PurePosixPath(path.replace("\\", "/"))
    return bool(path.strip()) and not pure.is_absolute() and ".." not in pure.parts


def _normal_form(path: str) -> str:
    """Return the path without a leading ./, doubled slashes, /./, or a final /."""
    return PurePosixPath(path).as_posix()


def cited_by(root: Path, changed: list[str]) -> dict[str, list[tuple[str, list[str]]]]:
    """Map each changed file to the claim pages that cite it and their symbols.

    Only path entries without a revision count. Pages that cannot be parsed
    are skipped, and changed files under the knowledge folder are ignored.
    """
    citations = _citations(root)
    result: dict[str, list[tuple[str, list[str]]]] = {}
    for file in changed:
        name = _normalize(root, file)
        if PurePosixPath(name).is_relative_to(KNOWLEDGE_DIR) or name in result:
            continue
        if pages := citations.get(name):
            result[name] = list(pages.items())
    return result


def _citations(root: Path) -> dict[str, dict[str, list[str]]]:
    """Map each cited path to the citing pages and the symbols they name."""
    citations: dict[str, dict[str, list[str]]] = {}
    for page in find_pages(root).claims:
        for _, item in _evidence_items(root / page):
            path = item.get("path")
            if "revision" in item or not isinstance(path, str):
                continue
            symbols = citations.setdefault(_normalize(root, path), {}).setdefault(
                page, []
            )
            symbol = item.get("symbol")
            if isinstance(symbol, str) and symbol not in symbols:
                symbols.append(symbol)
    return citations


def _front_matter(page: Path) -> dict[str, object] | None:
    """Return the front matter fields of a page, or None if it has none to read."""
    try:
        meta, _, _ = _split_front_matter(page.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError):
        return None
    return meta


def _evidence_items(page: Path) -> list[tuple[int, dict[object, object]]]:
    """Return the mapping entries of a page's evidence with their numbers.

    A page that cannot be read or parsed has none.
    """
    meta = _front_matter(page)
    evidence = meta.get("evidence") if meta is not None else None
    if not isinstance(evidence, list):
        return []
    return [
        (index, item)
        for index, item in enumerate(evidence, start=1)
        if isinstance(item, dict)
    ]


def _normalize(root: Path, file: str) -> str:
    name = file.replace("\\", "/")
    if PurePosixPath(name).is_absolute():
        try:
            name = Path(name).resolve().relative_to(root.resolve()).as_posix()
        except ValueError:
            return name
    while name.startswith("./"):
        name = name[2:]
    return PurePosixPath(name).as_posix()


def main(argv: list[str] | None = None) -> int:
    """Run the check, or the changed-files listing with --changed."""
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--root",
        type=Path,
        default=Path(__file__).resolve().parents[2],
        help="repository root (default: the repository that holds this script)",
    )
    parser.add_argument(
        "--changed",
        action="store_true",
        help="list the claim pages that cite the FILE arguments, warn about the "
        "missing links of the notes and principles among them, and always exit 0",
    )
    parser.add_argument(
        "files",
        nargs="*",
        metavar="FILE",
        help="check only what these changed files touch (default: every claim "
        "page); put -- before them when a name may start with -",
    )
    args = parser.parse_args(argv)
    root: Path = args.root
    if args.changed:
        _print_citations(cited_by(root, args.files))
        for warning in check_backlinks(root, args.files):
            print(warning.render())
        return 0
    if args.files:
        findings = check_files(root, args.files)
        warnings: list[Finding] = []
        summary = f"{len(args.files)} files"
    else:
        pages = find_pages(root)
        findings = check(root)
        warnings = check_backlinks(root)
        summary = f"{len(pages.claims)} claim pages, {len(pages.exempt)} exempt"
    for finding in [*findings, *warnings]:
        print(finding.render())
    counts = f"{len(findings)} errors"
    if warnings:
        counts += f", {len(warnings)} warnings"
    print(f"knowledge pages: {summary}; {counts}")
    return 1 if findings else 0


def _print_citations(citations: dict[str, list[tuple[str, list[str]]]]) -> None:
    if not citations:
        return
    print(
        "Knowledge pages cite files changed here. Check that each page still "
        "holds. If a behavior note no longer holds, update it in the same pull "
        "request. If a principle no longer holds, raise it: a principle changes "
        "only after a public discussion, in a pull request of its own."
    )
    for file, pages in citations.items():
        print(file)
        for page, symbols in pages:
            print(f"  {page}" + (f" ({', '.join(symbols)})" if symbols else ""))


if __name__ == "__main__":
    sys.exit(main())
