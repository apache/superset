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
"""Static diagnostics for the format arguments in widget templates.

This recognizes quoted arguments of known helpers, not general Handlebars syntax.
Dynamic expressions remain the renderer's responsibility. Templates are never run.
"""

from __future__ import annotations

import inspect
import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from typing import Any, TYPE_CHECKING

from pydantic import ValidationError, ValidationInfo
from pydantic_core import InitErrorDetails, PydanticCustomError
from superset_core.widgets.base import PREVIOUS_VALUES

from superset.utils.number_format import D3_FORMAT_RE, is_valid_d3_format
from superset.utils.time_format import (
    is_valid_d3_time_format,
    TIME_DIRECTIVE as D3_TIME_DIRECTIVE,
)

if TYPE_CHECKING:
    from superset_core.widgets import Widget

TIME_DIRECTIVE = re.compile(D3_TIME_DIRECTIVE)
COMMENT_END = re.compile(r"--~?\}\}")
RAW_OPEN = re.compile(r"\{\{\{\{([^\s{}]+)\}\}\}\}")
# Whitespace control sits outside a triple stash's third brace (``{{~{x}~}}``),
# and a bracketed path segment may hold quotes, braces or a ``[``
# (``data.[Men's]``). A ``[`` only ever opens a segment, which ends at the
# first ``]``, so no text matches two ways.
EXPRESSION = re.compile(
    r"\{\{~?\{?~?(?P<body>(?:\"(?:\\.|[^\"\\])*\"|"
    r"'(?:\\.|[^'\\])*'|\[[^\]]*\]|[^\"'{}\[])*)~?\}?~?\}\}"
)
# A bracketed path segment such as ``data.[Total Sales]`` is one token, as in
# Handlebars, even with a space inside.
TOKEN = re.compile(
    r"\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|[()]|(?:\[[^\[\]]*\]|[^\s()\"'])+"
)
# Match bounded bodies first; overlapping whitespace quantifiers can backtrack.
MARKDOWN_FORMAT = re.compile(r"\{\{([^{}]*)\}\}")
MARKDOWN_FIELD = re.compile(r"[^|#/\s]+")
MISSING = object()
# Registered by src/features/canvas/echarts/template.ts, beside the Handlebars
# built-ins. Any other helper given arguments renders as its error message.
TEMPLATE_HELPERS = frozenset({"formatNumber", "formatDate", "default"})
BUILTIN_HELPERS = frozenset({"if", "unless", "each", "with", "lookup", "log"})
KNOWN_HELPERS = TEMPLATE_HELPERS | BUILTIN_HELPERS
HELPER_NAME = re.compile(r"[A-Za-z_][\w-]*")
# What separates the tokens of an expression; without one there are no arguments.
ARGUMENT_SEPARATOR = re.compile(r"[\s()\"']")
NAMED_ARGUMENT = re.compile(r"[^=\s]+=")
# Text a template draws as written that only means something elsewhere: an
# HTML line break, or a placeholder of ECharts' own template strings.
LINE_BREAK = re.compile(r"<br\s*/?>", re.IGNORECASE)
ECHARTS_PLACEHOLDER = re.compile(r"\{(?:[a-e]\d*|value|@[^{}]*)\}")
# Two literal dollar signs right before a value the template fills in.
DOUBLED_DOLLAR = re.compile(r"\$\$(?=\{)")
# What each registered helper reads; it ignores anything more.
HELPER_ARGUMENTS = {
    "formatNumber": "a value and a format",
    "formatDate": "a value and a format",
    "default": "a value and a fallback",
}


def format_rules_apply(info: ValidationInfo) -> bool:
    """Format rules run only at the write boundary, which passes previous props.

    Reads that parse saved props (normalization, schema enrichment) carry no
    ``PREVIOUS_VALUES`` key, so a grandfathered legacy format never makes them
    fall back to the raw props.
    """
    return isinstance(info.context, dict) and PREVIOUS_VALUES in info.context


def control_value_errors(
    widget: type[Widget],
    control_values: dict[str, Any] | None,
    previous_values: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """``widget``'s commit-time errors, passing saved props only where accepted.

    An extension widget may override ``validate_control_values`` with the
    signature that predates ``previous_values``; it keeps working, without
    grandfathering unchanged values.
    """
    method = widget.validate_control_values
    try:
        parameters = inspect.signature(method).parameters.values()
    except (TypeError, ValueError):
        return method(control_values)
    if any(
        parameter.name == "previous_values"
        or parameter.kind is inspect.Parameter.VAR_KEYWORD
        for parameter in parameters
    ):
        return method(control_values, previous_values=previous_values)
    return method(control_values)


def previous_value(info: ValidationInfo, *path: str) -> object:
    """Read trusted prior props passed by the write boundary, never by the client."""
    value = (info.context or {}).get(PREVIOUS_VALUES)
    for part in path:
        if not isinstance(value, dict) or part not in value:
            return MISSING
        value = value[part]
    return value


def _comment_end(source: str, opening: int) -> int:
    """Find a comment terminator in one scan, including whitespace control."""
    if source.startswith("!--", opening):
        closing = COMMENT_END.search(source, opening + 3)
        return closing.end() if closing is not None else -1
    end = source.find("}}", opening + 1)
    return end + 2 if end >= 0 else -1


def _segments(source: str) -> Iterator[tuple[int, int, str | None]]:
    """Each raw block, comment and expression in one scan: its start, its end,
    and an expression's body (``None`` for the other two).

    An unclosed raw block or comment, or a ``{{`` that opens no expression,
    ends the scan with an end of ``-1``: Handlebars cannot parse such a
    template, and scanning on would rescan the rest from every later ``{{``.
    An escaped ``\\{{`` starts nothing.
    """
    cursor = 0
    while (start := source.find("{{", cursor)) >= 0:
        cursor = start + 2
        back = start
        while back and source[back - 1] == "\\":
            back -= 1
        if (start - back) % 2:
            continue
        body: str | None = None
        opening = cursor + (source[cursor : cursor + 1] == "~")
        if raw := RAW_OPEN.match(source, start):
            closing = source.find("{{{{/" + raw[1] + "}}}}", raw.end())
            end = closing + len(raw[1]) + 9 if closing >= 0 else -1
        elif source.startswith("!", opening):
            end = _comment_end(source, opening)
        elif expression := EXPRESSION.match(source, start):
            end, body = expression.end(), expression["body"]
        else:
            end = -1
        yield start, end, body
        if end < 0:
            return
        cursor = end


Expression = tuple[int, str]


def _scan(source: str) -> tuple[list[Expression], list[str]]:
    """A template's expressions, each as its start and body, and the runs of
    text it draws as written between them, from one scan.

    Comments draw nothing, and raw blocks are literal on purpose, so neither
    is part of a run.
    """
    expressions: list[Expression] = []
    text: list[str] = []
    run = 0
    for start, end, body in _segments(source):
        text.append(source[run:start])
        if end < 0:
            return expressions, text
        run = end
        if body is not None:
            expressions.append((start, body))
    text.append(source[run:])
    return expressions, text


def template_expressions(source: str) -> list[Expression]:
    """Each expression's start and body, skipping comments and raw blocks."""
    return _scan(source)[0]


def markdown_arguments(source: str) -> Iterator[FormatArgument]:
    """Split Markdown placeholders without a backtracking format regex."""
    for match in MARKDOWN_FORMAT.finditer(source):
        field, separator, spec = match[1].partition("|")
        if separator and MARKDOWN_FIELD.fullmatch(field.strip()) and spec.strip():
            yield FormatArgument("formatNumber", spec.strip(), match.start())


def markdown_bound(props: dict[str, Any]) -> bool:
    """Match the Markdown renderer's effective data-binding condition: a
    dataset or a semantic view, as ``datasourceOf`` reads the binding."""
    binding = props.get("dataBinding")
    return isinstance(binding, dict) and bool(
        binding.get("datasetId") or binding.get("semanticViewId")
    )


@dataclass(frozen=True)
class FormatArgument:
    """One statically quoted helper format, with its enclosing expression span."""

    helper: str
    format: str
    start: int


def _closing_parentheses(tokens: list[str]) -> dict[int, int]:
    """Where each ``(`` token's subexpression ends: the index of its ``)``."""
    closing: dict[int, int] = {}
    open_at: list[int] = []
    for index, part in enumerate(tokens):
        if part == "(":
            open_at.append(index)
        elif part == ")" and open_at:
            closing[open_at.pop()] = index
    return closing


def _after_argument(tokens: list[str], cursor: int, closing: dict[int, int]) -> int:
    """Skip one helper argument, including a nested subexpression."""
    if cursor >= len(tokens) or tokens[cursor] != "(":
        return cursor + 1
    # An unclosed subexpression runs to the end.
    return closing.get(cursor, len(tokens) - 1) + 1


def format_arguments(expressions: Iterable[Expression]) -> Iterator[FormatArgument]:
    """Yield literal format arguments without interpreting comments or expressions."""
    for start, body in expressions:
        if "formatNumber" not in body and "formatDate" not in body:
            continue
        tokens = TOKEN.findall(body.strip().strip("~"))
        closing = _closing_parentheses(tokens)
        for index, token in enumerate(tokens):
            if token not in {"formatNumber", "formatDate"}:
                continue
            if index and tokens[index - 1] != "(":
                continue
            cursor = _after_argument(tokens, index + 1, closing)
            if cursor >= len(tokens) or tokens[cursor][:1] not in {"'", '"'}:
                continue
            literal = tokens[cursor][1:-1]
            literal = re.sub(r"\\(['\"\\])", r"\1", literal)
            yield FormatArgument(token, literal, start)


@dataclass(frozen=True)
class HelperCall:
    """A helper invocation: a mustache or subexpression that passes arguments."""

    name: str
    params: int
    named: tuple[str, ...]
    start: int


def _calls(tokens: list[str], start: int) -> Iterator[HelperCall]:
    """The calls in one expression's tokens, without recursing on nesting."""
    # Each open call: its name, positional argument count and named arguments.
    stack: list[tuple[str, list[int], list[str]]] = [(tokens[0], [0], [])]
    value_follows = False
    cursor = 1
    while cursor < len(tokens):
        part = tokens[cursor]
        cursor += 1
        if part == "(":
            if cursor < len(tokens) and tokens[cursor] not in {"(", ")"}:
                if not value_follows:
                    stack[-1][1][0] += 1
                stack.append((tokens[cursor], [0], []))
                cursor += 1
            value_follows = False
        elif part == ")":
            if len(stack) > 1:
                name, params, named = stack.pop()
                yield HelperCall(name, params[0], tuple(named), start)
            value_follows = False
        elif value_follows:
            value_follows = False
        elif part[:1] not in {"'", '"'} and (key := NAMED_ARGUMENT.match(part)):
            stack[-1][2].append(key[0][:-1])
            # ``key="text"`` and ``key=(sub)`` split into two tokens.
            value_follows = part == key[0]
        else:
            stack[-1][1][0] += 1
    while stack:
        name, params, named = stack.pop()
        yield HelperCall(name, params[0], tuple(named), start)


def helper_calls(expressions: Iterable[Expression]) -> Iterator[HelperCall]:
    """Every call a template makes that passes arguments, nested ones included."""
    for start, body in expressions:
        body = body.strip().strip("~")
        # A single token passes nothing; most expressions are one field read.
        if not ARGUMENT_SEPARATOR.search(body):
            continue
        tokens = TOKEN.findall(body)
        if tokens[:1] == ["else"]:
            tokens = tokens[1:]
        if not tokens or tokens[0][:1] in {"/", ">", "*"}:
            continue
        if tokens[0][:1] in {"#", "^", "&"}:
            tokens = [tokens[0][1:], *tokens[1:]] if tokens[0][1:] else tokens[1:]
        if not tokens or tokens[0] in {"(", ")"}:
            continue
        yield from _calls(tokens, start)


def unknown_helpers(calls: Iterable[HelperCall]) -> list[str]:
    """Helpers a template calls with arguments that the renderer does not have."""
    # Keyed for membership: a template may call many distinct names.
    names: dict[str, None] = {}
    for call in calls:
        if (
            (call.params or call.named)
            and call.name != "this"
            and HELPER_NAME.fullmatch(call.name)
            and call.name not in KNOWN_HELPERS
        ):
            names.setdefault(call.name, None)
    return list(names)


def ignored_arguments(calls: Iterable[HelperCall]) -> list[tuple[HelperCall, str]]:
    """Calls to registered helpers passing arguments those helpers never read."""
    found: list[tuple[HelperCall, str]] = []
    for call in calls:
        if call.name not in HELPER_ARGUMENTS:
            continue
        if call.named:
            found.append((call, f"{call.named[0]}="))
        elif call.params > 2:
            found.append((call, "a third argument"))
    return found


def template_strings(
    value: object, path: tuple[str | int, ...] = ()
) -> Iterator[tuple[tuple[str | int, ...], str]]:
    """Find explicit $template markers without inspecting native ECharts strings."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "$template" and isinstance(item, str):
                yield (*path, key), item
            else:
                yield from template_strings(item, (*path, key))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from template_strings(item, (*path, index))


def native_templates(
    value: object, path: tuple[str | int, ...] = ()
) -> Iterator[tuple[tuple[str | int, ...], str]]:
    """Find native ECharts template strings: the string ``formatter`` values."""
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "formatter" and isinstance(item, str):
                yield (*path, key), item
            else:
                yield from native_templates(item, (*path, key))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from native_templates(item, (*path, index))


def _error(path: tuple[str | int, ...], message: str) -> InitErrorDetails:
    """Attach a diagnostic to the property containing the format argument."""
    return {"type": PydanticCustomError("widget_format", message), "loc": path}


def _format_errors(expressions: list[Expression], calls: list[HelperCall]) -> list[str]:
    """Malformed literal formats, then arguments helpers ignore, one per expression."""
    messages: list[str] = []
    refused: set[int] = set()
    for argument in format_arguments(expressions):
        spec = argument.format
        if argument.helper == "formatNumber" and not is_valid_d3_format(spec):
            refused.add(argument.start)
            messages.append(
                f"Invalid d3 number format {spec!r}; use a d3-format "
                "specifier such as ',.2f' or '$,.2s', or a supported "
                "named format."
            )
        elif argument.helper == "formatDate" and not is_valid_d3_time_format(spec):
            refused.add(argument.start)
            messages.append(
                f"Invalid date format {spec!r}: formatDate requires a "
                "d3-time-format % directive (for example '%b %Y') or "
                "a registered named format such as 'smart_date'. "
                "Put constant text outside formatDate."
            )
    for call, ignored in ignored_arguments(calls):
        if call.start in refused:
            continue
        refused.add(call.start)
        messages.append(
            f"{call.name} takes {HELPER_ARGUMENTS[call.name]}; it ignores "
            f"{ignored}, so the value is drawn as if it were not there."
            + (
                " To show thousands or millions, use a d3 format that "
                "scales, such as '$,.3s' ($1.23M)."
                if call.name == "formatNumber"
                else ""
            )
        )
    return messages


def template_errors(source: str) -> list[str]:
    """Why a template would not draw as its author wrote it, if it would not."""
    # One scan feeds every check: templates can be large, and writes run this.
    expressions, runs = _scan(source)
    calls = list(helper_calls(expressions))
    messages = [
        f"Unknown template helper {name!r}: a template can call "
        "formatNumber, formatDate and default, and the Handlebars "
        "built-ins (if, unless, each, with, lookup). Any other "
        "helper draws its error instead of the value. To scale a "
        "number, use a d3 format such as '$,.3s' ($1.23M)."
        for name in unknown_helpers(calls)
    ]
    text = [run for run in runs if run]
    if found := next((m[0] for run in text for m in LINE_BREAK.finditer(run)), None):
        messages.append(
            f"{found} is HTML, but templates are drawn as plain text, so it "
            "would show as written: put a new line (\\n) in the template."
        )
    if found := next(
        (m[0] for run in text for m in ECHARTS_PLACEHOLDER.finditer(run)), None
    ):
        messages.append(
            f"{found} is an ECharts placeholder, which a template does not "
            "fill in, so it would show as written: use {{seriesName}} for {a}, "
            "{{name}} for {b}, {{value}} for {c} or {value}, and {{percent}} "
            "for {d}."
        )
    if any(source[start - 2 : start] == "$$" for start, _ in expressions):
        messages.append(
            "'$$' before a {{...}} value draws two dollar signs "
            "($$10M): write one '$', or use a currency format such as "
            "'$,.3s' with no literal dollar."
        )
    return messages + _format_errors(expressions, calls)


def validate_template_formats(
    value: str | dict[str, Any], previous: object = MISSING
) -> None:
    """Reject the changed templates ``template_errors`` finds a problem in."""
    templates = [((), value)] if isinstance(value, str) else template_strings(value)
    old: dict[tuple[str | int, ...], object] = (
        {(): previous}
        if isinstance(previous, str)
        else dict(template_strings(previous))
    )
    # A saved source is unchanged wherever it moved, e.g. after a series insert.
    unchanged = {source for source in old.values() if isinstance(source, str)}
    errors = [
        _error(path, message)
        for path, source in templates
        if source not in unchanged
        for message in template_errors(source)
    ]
    if errors:
        raise ValidationError.from_exception_data("Widget template formats", errors)


def validate_native_formats(
    value: str | dict[str, Any], previous: object = MISSING
) -> None:
    """Reject native ECharts templates that draw two dollar signs before a value."""
    templates = [((), value)] if isinstance(value, str) else native_templates(value)
    unchanged = (
        {previous}
        if isinstance(previous, str)
        else {source for _, source in native_templates(previous)}
    )
    errors = [
        _error(
            path,
            "'$$' before {value} draws two dollar signs ($$10M): the template "
            "fills in {value} alone, so write '${value}' for one.",
        )
        for path, source in templates
        if source not in unchanged and DOUBLED_DOLLAR.search(source)
    ]
    if errors:
        raise ValidationError.from_exception_data("Widget template formats", errors)


def validate_markdown_formats(source: str) -> None:
    """Validate the pipe-number syntax actually consumed by Markdown widgets."""
    for argument in markdown_arguments(source):
        spec = argument.format
        # String helpers and date-looking pipes are not numeric instructions.
        # The renderer ignores pipe formats for nonnumeric values; validation
        # must not guess field types or reject ordinary helper names like upper.
        if TIME_DIRECTIVE.search(spec) or not re.search(r"[0-9$,.%+<>=^~()]", spec):
            continue
        if not is_valid_d3_format(spec):
            raise ValidationError.from_exception_data(
                "Markdown formats",
                [
                    _error(
                        ("content",),
                        f"Invalid d3 number format {spec!r}; use a "
                        "d3-format specifier such as ',.2f' or '$,.2s'.",
                    )
                ],
            )


def _has_currency(spec: str) -> bool:
    """Distinguish the d3 currency directive from a dollar used as padding."""
    match = D3_FORMAT_RE.fullmatch(spec)
    return bool(match and match[4] == "$")


def format_warnings(widget_type: str | None, props: dict[str, Any]) -> list[str]:
    """Advisory duplicate-currency lint for previews; never rewrite author text."""
    templates = (
        list(template_strings(props.get("echartsOptions", {}), ("echartsOptions",)))
        if widget_type == "echarts"
        else []
    )
    chrome = props.get("chrome")
    if (
        widget_type == "echarts"
        and isinstance(chrome, dict)
        and isinstance(chrome.get("tooltipTemplate"), str)
    ):
        templates.append((("chrome", "tooltipTemplate"), chrome["tooltipTemplate"]))
    warnings: list[str] = []
    for path, source in templates:
        if any(
            _has_currency(arg.format) and source[arg.start - 1 : arg.start] == "$"
            for arg in format_arguments(template_expressions(source))
            if arg.helper == "formatNumber"
        ):
            location = "/props/" + "/".join(
                str(part).replace("~", "~0").replace("/", "~1") for part in path
            )
            warnings.append(
                f"{location}: a literal dollar precedes a formatNumber currency "
                "format; this can display two currency symbols. Remove one "
                "currency affix; the template has not been changed."
            )
    if (
        widget_type == "markdown"
        and markdown_bound(props)
        and isinstance(props.get("content"), str)
    ):
        source = props["content"]
        if any(
            _has_currency(arg.format) and source[arg.start - 1 : arg.start] == "$"
            for arg in markdown_arguments(source)
        ):
            warnings.append(
                "/props/content: a literal dollar precedes a currency format; "
                "this can display two currency symbols. Remove one currency "
                "affix; the template has not been changed."
            )
    return warnings
