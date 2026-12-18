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
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any, TYPE_CHECKING

from pydantic import ValidationError, ValidationInfo
from pydantic_core import InitErrorDetails, PydanticCustomError

from superset.utils.number_format import D3_FORMAT_RE, is_valid_d3_format

if TYPE_CHECKING:
    from superset_core.widgets import Widget

# Registered by src/setup/setupFormatters.ts, not ECharts' native date tokens.
NAMED_TIME_FORMATS = frozenset(
    {"smart_date", "smart_date_verbose", "smart_date_detailed"}
)
TIME_DIRECTIVE = re.compile(r"%[-_0]?[aAbBcdefgGHIjLmMpqQsSuUVwWxXyYZ%]")
TIME_TOKENS = re.compile(r"%[-_0]?(.)")
COMMENT_END = re.compile(r"--~?\}\}")
RAW_OPEN = re.compile(r"\{\{\{\{([^\s{}]+)\}\}\}\}")
EXPRESSION = re.compile(
    r"\{\{\{?~?(?P<body>(?:\"(?:\\.|[^\"\\])*\"|"
    r"'(?:\\.|[^'\\])*'|[^\"'{}])*)~?\}\}\}?"
)
TOKEN = re.compile(r"\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|[()]|[^\s()\"']+")
# Match bounded bodies first; overlapping whitespace quantifiers can backtrack.
MARKDOWN_FORMAT = re.compile(r"\{\{([^{}]*)\}\}")
MARKDOWN_FIELD = re.compile(r"[^|#/\s]+")
MISSING = object()


def format_rules_apply(info: ValidationInfo) -> bool:
    """Format rules run only at the write boundary, which passes previous props.

    Reads that parse saved props (normalization, schema enrichment) carry no
    validation context, so a grandfathered legacy format never makes them fall
    back to the raw props.
    """
    return isinstance(info.context, dict) and "previous_values" in info.context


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
    value = (info.context or {}).get("previous_values")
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


def template_expressions(source: str) -> Iterator[tuple[int, str]]:
    """Scan comments/raw blocks once, including whitespace-control comments."""
    cursor = 0
    while (start := source.find("{{", cursor)) >= 0:
        cursor = start + 2
        back = start
        while back and source[back - 1] == "\\":
            back -= 1
        if (start - back) % 2:
            continue
        if raw := RAW_OPEN.match(source, start):
            end = source.find("{{{{/" + raw[1] + "}}}}", raw.end())
            if end < 0:
                return
            cursor = end + len(raw[1]) + 9
            continue
        opening = cursor + (source[cursor : cursor + 1] == "~")
        if source.startswith("!", opening):
            cursor = _comment_end(source, opening)
            if cursor < 0:
                return
            continue
        if expression := EXPRESSION.match(source, start):
            cursor = expression.end()
            yield start, expression["body"]


def markdown_arguments(source: str) -> Iterator[FormatArgument]:
    """Split Markdown placeholders without a backtracking format regex."""
    for match in MARKDOWN_FORMAT.finditer(source):
        field, separator, spec = match[1].partition("|")
        if separator and MARKDOWN_FIELD.fullmatch(field.strip()) and spec.strip():
            yield FormatArgument("formatNumber", spec.strip(), match.start())


def markdown_bound(props: dict[str, Any]) -> bool:
    """Match the Markdown renderer's effective data-binding condition."""
    binding = props.get("dataBinding")
    return isinstance(binding, dict) and bool(binding.get("datasetId"))


@dataclass(frozen=True)
class FormatArgument:
    """One statically quoted helper format, with its enclosing expression span."""

    helper: str
    format: str
    start: int


def _after_argument(tokens: list[str], cursor: int) -> int:
    """Skip one helper argument, including a nested subexpression."""
    if cursor >= len(tokens) or tokens[cursor] != "(":
        return cursor + 1
    depth = 1
    cursor += 1
    while cursor < len(tokens) and depth:
        depth += (tokens[cursor] == "(") - (tokens[cursor] == ")")
        cursor += 1
    return cursor


def format_arguments(source: str) -> Iterator[FormatArgument]:
    """Yield literal format arguments without interpreting comments or expressions."""
    for start, body in template_expressions(source):
        tokens = TOKEN.findall(body.strip().strip("~"))
        for index, token in enumerate(tokens):
            if token not in {"formatNumber", "formatDate"}:
                continue
            if index and tokens[index - 1] != "(":
                continue
            cursor = _after_argument(tokens, index + 1)
            if cursor >= len(tokens) or tokens[cursor][:1] not in {"'", '"'}:
                continue
            literal = tokens[cursor][1:-1]
            literal = re.sub(r"\\(['\"\\])", r"\1", literal)
            yield FormatArgument(token, literal, start)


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


def _error(path: tuple[str | int, ...], message: str) -> InitErrorDetails:
    """Attach a diagnostic to the property containing the format argument."""
    return {"type": PydanticCustomError("widget_format", message), "loc": path}


def _valid_time_format(spec: str) -> bool:
    """Accept time formats the registry resolves, without literal-only text."""
    # The registry resolves an exact "" to its default (smart_date), as when
    # the argument is omitted; whitespace alone is not trimmed to the default.
    if spec == "":
        return True
    return bool(
        TIME_DIRECTIVE.search(spec) or spec.strip() in NAMED_TIME_FORMATS
    ) and not any(directive in "DFh" for directive in TIME_TOKENS.findall(spec))


def validate_template_formats(
    value: str | dict[str, Any], previous: object = MISSING
) -> None:
    """Reject malformed literal number formats and constant date-helper formats."""
    templates = [((), value)] if isinstance(value, str) else template_strings(value)
    old: dict[tuple[str | int, ...], object] = (
        {(): previous}
        if isinstance(previous, str)
        else dict(template_strings(previous))
    )
    # A saved source is unchanged wherever it moved, e.g. after a series insert.
    unchanged = {source for source in old.values() if isinstance(source, str)}
    errors: list[InitErrorDetails] = []
    for path, source in templates:
        if source in unchanged:
            continue
        for argument in format_arguments(source):
            spec = argument.format
            if argument.helper == "formatNumber" and not is_valid_d3_format(spec):
                errors.append(
                    _error(
                        path,
                        f"Invalid d3 number format {spec!r}; use a d3-format "
                        "specifier such as ',.2f' or '$,.2s', or a supported "
                        "named format.",
                    )
                )
            elif argument.helper == "formatDate" and not _valid_time_format(spec):
                errors.append(
                    _error(
                        path,
                        f"Invalid date format {spec!r}: formatDate requires a "
                        "d3-time-format % directive (for example '%b %Y') or "
                        "a registered named format such as 'smart_date'. "
                        "Put constant text outside formatDate.",
                    )
                )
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
            for arg in format_arguments(source)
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
