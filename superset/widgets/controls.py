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
Pydantic control models for built-in Dashboard V2 widgets.

Field aliases are the camelCase names the frontend reads from ``node.props``
(e.g. ``datasetId``); Pydantic emits JSON Schema by alias by default, so the
served schema's property names match what widgets and ``fetchQueryData`` use.

Genuinely-required controls (``metrics``, ``dataBinding``) carry
no default so they land in the schema's ``required`` array. That is what makes
the MCP "minimum viable object" view meaningful: it surfaces exactly those
mandatory leaves, leaving optional/styling fields behind a drill-in.
"""

from __future__ import annotations

import re
from typing import Annotated, Any, ClassVar, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Discriminator,
    Field,
    field_validator,
    model_validator,
    Tag,
    TypeAdapter,
    ValidationError,
    ValidationInfo,
    ValidatorFunctionWrapHandler,
    WithJsonSchema,
)
from pydantic_core import PydanticCustomError
from superset_core.widgets import MetricControl
from superset_core.widgets.base import PARTIAL_VALUES

from superset.utils.number_format import (
    D3_FORMAT_RE,
    is_valid_d3_format,
    LEGACY_FORMAT_SHIMS,
)
from superset.utils.time_format import is_valid_d3_time_format
from superset.widgets.format_validation import (
    format_rules_apply,
    markdown_bound,
    previous_value,
    validate_markdown_formats,
    validate_native_formats,
    validate_template_formats,
)

FilterScalar = str | int | float | bool

# The option keys ECharts calls as functions and otherwise draws as text: any
# string that starts like a function is refused there.
_FUNCTION_KEYS = frozenset({"formatter", "valueFormatter"})
# JavaScript source rather than a template: `function (p) {...}` or an arrow
# function. ECharts template strings (`{c} USD`) don't match.
_JAVASCRIPT_FUNCTION = re.compile(
    r"^\s*(?:async\s+)?(?:function\b\s*[^\s(]*\s*\(|(?:\([^)]*\)|[A-Za-z0-9_$]+)\s*=>)"
)
# Elsewhere a string may be prose (`"2023 => 2024"`, `"function (beta) x"`),
# so only a whole function counts: one with a braced body, or an arrow whose
# body is braced or uses its parameters.
_WHOLE_FUNCTION = re.compile(
    r"^\s*(?:async\s+)?function\b\s*[^\s(]*\s*\([^)]*\)\s*\{[\s\S]*\}\s*$"
)
_ARROW_FUNCTION = re.compile(
    r"^\s*(?:async\s+)?(?:\((?P<params>[^)]*)\)|(?P<param>[A-Za-z0-9_$]+))\s*=>\s*(?P<body>[\s\S]+)$"
)
# JavaScript's `\w` is ASCII, so the server reads a name as the renderer does.
_IDENTIFIER = re.compile(r"[A-Za-z0-9_$]+")
FUNCTION_ALTERNATIVES = (
    'use {"$template": "<Handlebars>"} where ECharts takes a formatter, a '
    "$bind marker for a value from the query, or an ECharts template string "
    "such as '{c} USD'"
)


def _is_function(text: str) -> bool:
    if _WHOLE_FUNCTION.match(text):
        return True
    if not (arrow := _ARROW_FUNCTION.match(text)):
        return False
    body = arrow["body"].strip()
    if body.startswith("{") and body.endswith("}"):
        return True
    if arrow["param"] is not None:
        return arrow["param"] in set(_IDENTIFIER.findall(body))
    # Every name in the list, so destructured and defaulted parameters count.
    params = set(_IDENTIFIER.findall(arrow["params"]))
    return not params or not params.isdisjoint(_IDENTIFIER.findall(body))


def javascript_functions(value: Any, path: str = "", key: str = "") -> list[str]:
    """Dotted paths of the strings in ``value`` that are JavaScript functions.

    A JSON option can't carry a function: ECharts draws the source text as a
    label or tooltip, or ignores it where it wanted a callback, so such a
    string is refused rather than stored.
    """
    if isinstance(value, str):
        if key in _FUNCTION_KEYS:
            function = bool(_JAVASCRIPT_FUNCTION.match(value))
        else:
            function = _is_function(value)
        return [path] if function else []
    if isinstance(value, dict):
        # Query values and Handlebars, not JavaScript; the renderer skips them.
        if "$bind" in value or isinstance(value.get("$template"), str):
            return []
        return [
            found
            for name, item in value.items()
            for found in javascript_functions(
                item, f"{path}.{name}" if path else name, name
            )
        ]
    if isinstance(value, list):
        return [
            found
            for index, item in enumerate(value)
            for found in javascript_functions(item, f"{path}[{index}]")
        ]
    return []


# Optional in the model, which checks that one source is set, but served as a
# plain type: an agent reads ``{"type": "integer"}`` more reliably than a
# nullable union.
SourceId = Annotated[int | None, WithJsonSchema({"type": "integer"})]


def _no_default(schema: dict[str, Any]) -> None:
    """The model's ``None`` marks a source unset; served with the plain type,
    ``default: null`` would contradict it."""
    schema.pop("default", None)


def _dynamic_no_default(schema: dict[str, Any]) -> None:
    _no_default(schema)
    schema["x-dynamic"] = True


def _dynamic_selection_version(schema: dict[str, Any]) -> None:
    """Enriched with the chosen semantic view's current version."""
    _no_default(schema)
    schema["x-dynamic"] = True
    schema["x-dependsOn"] = ["semanticViewId"]


ColumnOperator = Literal[
    "=",
    "!=",
    ">",
    ">=",
    "<",
    "<=",
    "LIKE",
    "NOT LIKE",
    "ILIKE",
    "NOT ILIKE",
    "IN",
    "NOT IN",
    "IS NULL",
    "IS NOT NULL",
    "IS TRUE",
    "IS FALSE",
    "TEMPORAL_RANGE",
]
NO_VALUE_OPERATORS = frozenset({"IS NULL", "IS NOT NULL", "IS TRUE", "IS FALSE"})
LIST_OPERATORS = frozenset({"IN", "NOT IN"})


class ColumnFilter(BaseModel):
    """A fixed filter on one column of the binding's dataset."""

    model_config = ConfigDict(extra="forbid")

    column: str = Field(min_length=1, description="A column of the dataset.")
    op: ColumnOperator = Field(
        description=(
            "LIKE / NOT LIKE / ILIKE / NOT ILIKE take % wildcards; IN / NOT IN "
            "take a list; IS NULL / IS NOT NULL / IS TRUE / IS FALSE take no "
            "value; TEMPORAL_RANGE takes a time range on a temporal column, "
            "such as `Last month` or `2024-01-01 : 2024-07-01`."
        ),
    )
    value: FilterScalar | list[FilterScalar] | None = Field(
        default=None,
        description=(
            "The value compared against: one scalar, a list for IN / NOT IN, "
            "omitted for IS NULL / IS NOT NULL / IS TRUE / IS FALSE."
        ),
    )

    @model_validator(mode="after")
    def _value_fits_operator(self) -> ColumnFilter:
        if self.op in NO_VALUE_OPERATORS:
            if self.value is not None:
                raise ValueError(f"{self.op} takes no value")
        elif self.op in LIST_OPERATORS:
            if not isinstance(self.value, list) or not self.value:
                raise ValueError(f"{self.op} takes a non-empty list of values")
        elif self.op == "TEMPORAL_RANGE":
            if not isinstance(self.value, str) or not self.value:
                raise ValueError("TEMPORAL_RANGE takes a time range string")
        elif self.value is None or isinstance(self.value, list):
            raise ValueError(f"{self.op} takes a single value")
        return self


class SqlFilter(BaseModel):
    """A free SQL predicate, on rows (``WHERE``) or on aggregates
    (``HAVING``)."""

    model_config = ConfigDict(extra="forbid")

    sql: str = Field(
        min_length=1,
        description=(
            "A boolean SQL expression in the dataset's dialect, e.g. "
            "`order_date >= '2024-01-01'` or `SUM(sales) > 1000` with "
            '`"clause": "HAVING"`.'
        ),
    )
    clause: Literal["WHERE", "HAVING"] = Field(
        default="WHERE",
        description="WHERE filters rows before aggregation, HAVING after it.",
    )


def _filter_kind(value: Any) -> str:
    """Which filter a stored value means, by the key only one of them has, so
    a bad value is reported against that filter's fields."""
    if isinstance(value, SqlFilter) or (isinstance(value, dict) and "sql" in value):
        return "sql"
    return "column"


BindingFilter = Annotated[
    Annotated[ColumnFilter, Tag("column")] | Annotated[SqlFilter, Tag("sql")],
    Discriminator(_filter_kind),
]

_binding_filters = TypeAdapter(list[BindingFilter])


def parse_binding_filters(value: Any) -> list[ColumnFilter | SqlFilter]:
    """``value`` as a binding's filters, or ``ValidationError`` whose locations
    are ``(index, field)``: the union tag pydantic puts between them is not a
    level of the stored value."""
    try:
        return _binding_filters.validate_python(value)
    except ValidationError as ex:
        errors = []
        for error in ex.errors(include_url=False):
            loc = error["loc"]
            if len(loc) >= 2 and loc[1] in ("column", "sql"):
                loc = (loc[0], *loc[2:])
            errors.append({**error, "loc": loc})
        raise ValidationError.from_exception_data(ex.title, errors) from None


class SortKey(BaseModel):
    """One sort key of a ``dataBinding``: a metric label or a dimension."""

    field: str = Field(
        min_length=1,
        description="A metric's label or a dimension column name.",
    )
    descending: bool = False


class SourceControls(BaseModel):
    """What a binding or filter queries: a dataset or a semantic view."""

    model_config = ConfigDict(
        populate_by_name=True,
        json_schema_extra={
            "oneOf": [{"required": ["datasetId"]}, {"required": ["semanticViewId"]}]
        },
    )

    dataset_id: SourceId = Field(
        default=None,
        alias="datasetId",
        title="Dataset ID",
        description="Numeric id of the dataset to query. Set this or semanticViewId.",
        json_schema_extra=_no_default,
    )
    semantic_view_id: SourceId = Field(
        default=None,
        alias="semanticViewId",
        title="Semantic view ID",
        description=(
            "Numeric id of the semantic view to query, from list_semantic_views. "
            "Set this or datasetId."
        ),
        json_schema_extra=_no_default,
    )
    semantic_selection_version: Annotated[
        str | None, WithJsonSchema({"type": "string"})
    ] = Field(
        default=None,
        alias="semanticSelectionVersion",
        title="Semantic selection version",
        description=(
            "For a semantic view: the selection version list_metrics returned "
            "with the metrics and dimensions used. Required by versioned views. "
            "Left out, the version stored for the same view is kept; a new "
            "source, or one stored without a version whose column changes, "
            "gets the view's current version."
        ),
        json_schema_extra=_dynamic_selection_version,
    )

    @model_validator(mode="after")
    def _one_source(self, info: ValidationInfo) -> SourceControls:
        # The control panel posts the values as the author fills them in, so
        # between sources there is a moment with neither or both; the choice
        # is checked when the widget is saved.
        if info.context and info.context.get(PARTIAL_VALUES):
            return self
        if (self.dataset_id is None) == (self.semantic_view_id is None):
            raise ValueError("Set exactly one of datasetId or semanticViewId")
        if self.semantic_selection_version is not None and self.dataset_id:
            raise ValueError("semanticSelectionVersion only applies to a semantic view")
        return self


# The grains a binding offers, as ISO 8601 durations (``TimeGrain`` values).
TimeGrainName = Literal["PT1H", "P1D", "P1W", "P1M", "P3M", "P1Y"]


class DataBinding(SourceControls, MetricControl):
    """Query binding for a data-backed widget (mirrors the frontend
    ``DataBindingSpec``). One source, ``datasetId`` or ``semanticViewId``, and
    ``metrics`` are mandatory; the rest are optional."""

    model_config = ConfigDict(populate_by_name=True)

    # Pydantic places an inherited field (``metrics``, from ``MetricControl``)
    # ahead of this class's own fields in ``model_fields`` regardless of
    # declaration order, so the rendered field order needs to be pinned
    # explicitly to match what this class served before composing MetricControl.
    # Enriched like the filters' field, but gated by the enricher itself: the
    # gate reads the top-level controls, where a binding's source isn't.
    semantic_selection_version: Annotated[
        str | None, WithJsonSchema({"type": "string"})
    ] = Field(
        default=None,
        alias="semanticSelectionVersion",
        title="Semantic selection version",
        description=(
            "For a semantic view: the selection version list_metrics returned "
            "with the metrics and dimensions used. Required by versioned views. "
            "Left out, the version stored for the same view is kept; a new "
            "binding, or one stored without a version whose metrics, "
            "dimensions, filters or sorting change, gets the view's current "
            "version."
        ),
        json_schema_extra=_dynamic_no_default,
    )

    field_order: ClassVar[list[str]] = [
        "datasetId",
        "semanticViewId",
        "semanticSelectionVersion",
        "metrics",
        "dimensions",
        "timeGrain",
        "filters",
        "orderBy",
        "rowLimit",
    ]

    dimensions: list[str] = Field(
        default_factory=list,
        title="Dimensions",
        description="Columns to group by (the categories / series).",
        json_schema_extra={"x-control": "column-multi"},
    )
    time_grain: TimeGrainName | None = Field(
        default=None,
        alias="timeGrain",
        title="Time grain",
        description=(
            "Groups the first dimension, which must be a temporal column, by "
            "this period: a monthly trend is `P1M` on a date dimension. "
            "`PT1H` hour, `P1D` day, `P1W` week, `P1M` month, `P3M` quarter, "
            "`P1Y` year; without `orderBy` the rows sort by period. Unset groups "
            "by the raw values. Row values stay in the query's form: a monthly "
            "period is `YYYY-MM` in templates and orderBy. A binding filter "
            "compares the raw column, so filter dates with a range, not a period."
        ),
    )
    filters: list[BindingFilter] = Field(
        default_factory=list,
        title="Filters",
        description=(
            "The chart's own fixed filters, all applied (AND), on top of what "
            "the canvas's filter widgets add at view time. "
            '`{"column": "country", "op": "=", "value": "FR"}` filters one '
            'column; `{"sql": "<predicate>"}` is a free SQL predicate, with '
            '`"clause": "HAVING"` to filter aggregates.'
        ),
    )
    row_limit: int = Field(
        default=1000,
        ge=1,
        alias="rowLimit",
        title="Row limit",
        description="Maximum number of rows to fetch.",
    )
    order_by: list[SortKey] = Field(
        default_factory=list,
        alias="orderBy",
        title="Sort",
        description=(
            "Sort keys applied before the row limit, e.g. "
            '`[{"field": "revenue", "descending": true}]` for a top N.'
        ),
    )

    @model_validator(mode="after")
    def _no_sql_filters_on_semantic_view(self, info: ValidationInfo) -> DataBinding:
        if info.context and info.context.get(PARTIAL_VALUES):
            return self
        if self.semantic_view_id is not None and any(
            isinstance(item, SqlFilter) for item in self.filters
        ):
            raise ValueError(
                "A semantic view takes column filters only, not SQL filters"
            )
        return self

    @field_validator("filters", mode="wrap")
    @classmethod
    def _filters_without_union_tags(
        cls, value: Any, handler: ValidatorFunctionWrapHandler
    ) -> Any:
        try:
            return handler(value)
        except ValidationError as ex:
            raise ValidationError.from_exception_data(
                ex.title,
                [
                    {**error, "loc": (error["loc"][0], *error["loc"][2:])}
                    if len(error["loc"]) >= 2 and error["loc"][1] in ("column", "sql")
                    else error
                    for error in ex.errors(include_url=False)
                ],
            ) from None


class MetricFormatInheritanceControls(BaseModel):
    """Compatibility state for widgets created before saved-format inheritance."""

    model_config = ConfigDict(populate_by_name=True)

    inherit_metric_formats: bool = Field(
        default=True,
        alias="inheritMetricFormats",
        title="Saved metric format inheritance",
        description=(
            "Compatibility state: schema-version upgrades set false to preserve "
            "legacy number displays. New widgets inherit saved metric formats."
        ),
        json_schema_extra={"x-hidden": True, "x-preserve-on-omit": True},
    )


class DisplayCurrency(BaseModel):
    """Classic currency shape; an explicit control never looks up a dataset symbol."""

    model_config = ConfigDict(populate_by_name=True, extra="forbid")

    symbol: str = Field(
        min_length=1,
        max_length=128,
        description=(
            'Explicit currency symbol/code, e.g. "USD" or "EUR". Required when '
            "currencyFormat is set; no default currency or dataset lookup. "
            '"AUTO" has no currency-code data in Canvas and displays a plain number.'
        ),
    )
    symbol_position: Literal["prefix", "suffix"] | None = Field(
        default=None,
        alias="symbolPosition",
        description="Symbol placement; omit to follow the deployment locale.",
    )

    @field_validator("symbol")
    @classmethod
    def _configured_symbol(cls, value: str) -> str:
        """Reject whitespace-only currency without changing configured symbols."""
        if not value.strip():
            raise ValueError("currencyFormat requires an explicit nonempty symbol")
        return value


class NumberDisplayControls(BaseModel):
    """Optional classic formats, shared by metric tiles and table columns."""

    model_config = ConfigDict(populate_by_name=True)

    number_format: str | None = Field(
        default=None,
        alias="numberFormat",
        max_length=128,
        title="Number format",
        description=(
            "Classic d3-format specifier or registered number format. "
            "Examples: ',.2f' for grouped decimals, '.2s' for 10M, '$.2s' for "
            "$10M, '.1%' for percentages. Omit/null/empty to follow the existing "
            "fallback/inheritance policy. currencyFormat takes precedence over a "
            "dollar directive in numberFormat."
        ),
    )
    currency_format: DisplayCurrency | None = Field(
        default=None,
        alias="currencyFormat",
        title="Currency format",
        description=(
            'Classic currency object, e.g. {"symbol":"USD","symbolPosition":"prefix"}. '
            "Requires an explicit symbol. Omit to inherit at render time. "
            "On a column, explicit null disables table/saved currency objects; "
            "at widget level null follows the existing fallback policy. "
            "Uses classic symbol spacing; for a compact literal dollar with no "
            "currency metadata use numberFormat '$.2s'."
        ),
    )

    @field_validator("number_format")
    @classmethod
    def _valid_number_format(cls, value: str | None) -> str | None:
        """Use the same number-format grammar as other Superset write boundaries."""
        if not is_valid_d3_format(value):
            raise ValueError("Invalid d3 number format; use ',.2f', '.2s' or '$.2s'")
        return value or None


class TableColumnDisplayControls(NumberDisplayControls):
    """Validate known display controls while preserving legacy AG Grid options."""

    model_config = ConfigDict(populate_by_name=True, extra="allow")

    date_format: str | None = Field(
        default=None,
        alias="dateFormat",
        max_length=128,
        title="Date format",
        description=(
            "Optional d3-time-format for this column only, e.g. '%b %Y' renders "
            "a monthly bucket as Jan 2003; '%Y-%m-%d' renders a date. "
            "Use percent directives or a registered name such as 'smart_date', "
            "not Moment tokens (MMM YYYY) or ECharts time templates. "
            "Applies only to temporal result columns: canonical query dates or "
            "epoch milliseconds are parsed as UTC. On temporal columns it "
            "takes precedence over number/currency formats for this column. "
            "Omit/null/empty to keep the original display, including YYYY-MM "
            "monthly buckets. Never changes row values or sorting."
        ),
    )

    @field_validator("date_format")
    @classmethod
    def _valid_date_format(cls, value: str | None) -> str | None:
        """Reject wrong-dialect and unsupported directives at the column path."""
        value = value.strip() if value is not None else None
        if not is_valid_d3_time_format(value):
            raise ValueError(
                "Invalid d3 date format; use '%b %Y', '%Y-%m-%d' or 'smart_date'; "
                "Moment tokens and directives %D, %F, %h are unsupported"
            )
        return value or None


# Pydantic serves inherited fields first; these pin the required Data control
# first and the hidden compatibility flag last, as ``DataBinding`` does.
class MetricTileControls(NumberDisplayControls, MetricFormatInheritanceControls):
    """Controls for the ``metric-tile`` widget (a single "big number")."""

    model_config = ConfigDict(populate_by_name=True)

    field_order: ClassVar[list[str]] = [
        "dataBinding",
        "numberFormat",
        "currencyFormat",
        "decimals",
        "prefix",
        "suffix",
        "label",
        "inheritMetricFormats",
    ]

    data_binding: DataBinding = Field(
        alias="dataBinding",
        title="Data",
        description=(
            "The query behind the tile. Resolve one metric; the first result "
            "row's value is shown."
        ),
    )
    decimals: int = Field(
        default=0,
        ge=0,
        le=10,
        title="Decimal places",
        description=(
            "Legacy full-value decimal places; positive values override saved "
            "numeric precision, but explicit numberFormat wins. Zero keeps "
            "the saved format or compact default."
        ),
    )
    prefix: str = Field(
        default="",
        title="Prefix",
        description=(
            'Text before the value (e.g. "$"); suppresses all inherited formats. '
            "Do not combine with an explicit currencyFormat."
        ),
    )
    suffix: str = Field(
        default="",
        title="Suffix",
        description=(
            'Text after the value (e.g. "%"); suppresses all inherited formats. '
            "Do not combine with an explicit currencyFormat."
        ),
    )
    label: str = Field(
        default="",
        title="Label",
        description="Caption under the number. Defaults to the column name.",
    )

    @model_validator(mode="after")
    def _no_duplicate_currency(self) -> MetricTileControls:
        """Reject conflicting affixes and currency, including registered aliases."""
        affix = self.prefix + self.suffix
        canonical = LEGACY_FORMAT_SHIMS.get(
            self.number_format or "", self.number_format or ""
        )
        spec = D3_FORMAT_RE.fullmatch(canonical)
        currency_directive = spec is not None and spec[4] == "$"
        # Name only keys the payload carries, at the key that conflicts.
        if affix and self.currency_format is not None:
            path = "currencyFormat"
            message = (
                "prefix/suffix and currencyFormat both add currency text; "
                "remove the affix or currencyFormat"
            )
        elif "$" in affix and currency_directive:
            path = "numberFormat"
            message = (
                "A '$' in prefix/suffix and numberFormat's currency directive "
                "both add a dollar sign; remove the '$' affix or use a "
                "numberFormat without a currency directive"
            )
        else:
            return self
        raise ValidationError.from_exception_data(
            "Metric tile display formats",
            [
                {
                    "type": PydanticCustomError("duplicate_currency", message),
                    "loc": (path,),
                }
            ],
        )


class AgGridTableControls(NumberDisplayControls, MetricFormatInheritanceControls):
    """Controls for the ``ag-grid-table`` widget (query results as a table)."""

    model_config = ConfigDict(populate_by_name=True)

    field_order: ClassVar[list[str]] = [
        "dataBinding",
        "numberFormat",
        "currencyFormat",
        "columnDefs",
        "inheritMetricFormats",
    ]

    data_binding: DataBinding = Field(
        alias="dataBinding",
        title="Data",
        description="The query whose rows fill the table.",
    )
    column_defs: list[TableColumnDisplayControls] = Field(
        default_factory=list,
        alias="columnDefs",
        title="Column definitions",
        description=(
            "Optional AG Grid column definitions. When empty, columns are "
            "derived one-to-one from the query result columns. Each object names "
            "a field and optional headerName. The table's own numberFormat and "
            "currencyFormat are the defaults for its metric columns; set "
            "numberFormat/currencyFormat on a column object to override one "
            "numeric column, including a numeric dimension. Per-column formats "
            "beat table defaults, then saved metric "
            "metadata. Set currencyFormat to null on a column to opt out of "
            "table and saved currency objects; numberFormat remains independent. "
            "Set dateFormat on a temporal column for an opt-in d3 date display "
            "such as '%b %Y'; omit it to keep the original values. "
            "Other AG Grid options are preserved."
        ),
        json_schema_extra={"x-control": "code", "x-language": "json"},
    )


class ChartControls(BaseModel):
    """
    Controls for the ``chart`` widget (a saved Explore chart).

    Props are stored as written and the renderer reads a numeric ``chartId``,
    so only that exact key and type are accepted: no ``chart_id`` alias and no
    numeric strings.
    """

    chart_id: int = Field(
        alias="chartId",
        ge=1,
        strict=True,
        title="Chart",
        description=(
            "Numeric id of the saved chart to show. The chart's own query and "
            "visualization settings are used; filters on the canvas that "
            "target its dataset narrow it as dashboard filters would."
        ),
        json_schema_extra={"x-dynamic": True},
    )


class MarkdownControls(BaseModel):
    """Controls for the ``markdown`` widget (rich text)."""

    model_config = ConfigDict(populate_by_name=True)

    @model_validator(mode="after")
    def _valid_number_formats(self, info: ValidationInfo) -> MarkdownControls:
        """Validate only active, changed numeric placeholders."""
        if not format_rules_apply(info):
            return self
        old = previous_value(info)
        if (
            self.data_binding
            and (self.data_binding.dataset_id or self.data_binding.semantic_view_id)
            and not (
                isinstance(old, dict)
                and markdown_bound(old)
                and old.get("content") == self.content
            )
        ):
            validate_markdown_formats(self.content)
        return self

    content: str = Field(
        title="Text",
        description=(
            "Markdown content rendered by the widget. With a dataBinding, "
            "`{{alias}}` is replaced by the first row's value for a metric "
            "or dimension alias, `{{alias|format}}` formats a number with a "
            "d3-format string (e.g. `{{revenue|$,.2s}}`), and "
            "`{{#rows}}...{{/rows}}` repeats its content once per row."
        ),
        json_schema_extra={"x-control": "markdown"},
    )
    data_binding: DataBinding | None = Field(
        default=None,
        alias="dataBinding",
        title="Data",
        description="Optional query whose results fill the content's placeholders.",
    )


class SeriesOverride(BaseModel):
    """One structured chart series' visual override, matched to a
    ``dataBinding`` metric by its stable label (the same label ECharts'
    `getMetricLabel`-equivalent computes and the query result column is
    named after), not by array position."""

    color: str = Field(
        default="",
        title="Color",
        description="Empty means no explicit color; the renderer chooses.",
        json_schema_extra={"x-control": "color"},
    )
    visible: bool = Field(
        default=True,
        title="Visible",
        description="Unchecking omits this series from the rendered chart.",
    )
    display_name: str = Field(
        default="",
        alias="displayName",
        title="Display name",
        description=(
            "Overrides the series' legend/tooltip label. Empty keeps the "
            "metric's own label."
        ),
    )


class EchartsCustomization(BaseModel):
    """Per-series overrides for a structured (``chartType`` set) echarts
    chart.

    ``series`` is ``x-dynamic``: inlined with one entry per ``dataBinding``
    metric once ``chartType`` is set, plus any already-stored override whose
    metric was since removed from ``dataBinding.metrics`` — so switching
    metrics around doesn't silently discard configuration (see
    ``Echarts._populate_chart_series``).
    """

    series: dict[str, SeriesOverride] = Field(
        default_factory=dict,
        title="Per-series overrides",
        json_schema_extra={
            "x-dynamic": True,
            "x-dependsOn": ["dataBinding", "chartType"],
        },
    )


class EchartsChrome(BaseModel):
    """Structured chart chrome — title, legend, tooltip, axis labels — each
    field independently optional and layered on top of the matching
    `echartsOptions` section. A field left at its default doesn't touch
    `echartsOptions` at all; only the specific key(s) a set field manages are
    merged onto that section, so an unmanaged sibling property there (e.g. a
    hand-authored `legend.orient`) survives.

    Deliberately flat (not grouped into `title`/`legend`/`tooltip`/`xAxis`/
    `yAxis` sub-objects — the natural modeling) rather than nested two levels
    under `chrome`: JsonForms' generated control panel only renders one level
    of nested-object properties (the same depth `DataBinding`/`Customization`
    already rely on), so a `chrome.title.text`-style double nesting would
    render an empty group with no fields inside it.
    """

    model_config = ConfigDict(populate_by_name=True)

    @field_validator("tooltip_template")
    @classmethod
    def _valid_template_formats(cls, value: str, info: ValidationInfo) -> str:
        """Apply the raw-template format rules to structured tooltips."""
        if format_rules_apply(info):
            validate_template_formats(
                value, previous_value(info, "chrome", "tooltipTemplate")
            )
        return value

    @field_validator("x_axis_format", "y_axis_format")
    @classmethod
    def _valid_axis_formats(cls, value: str, info: ValidationInfo) -> str:
        """Apply the native-template rules to the structured axis formats."""
        if format_rules_apply(info) and info.field_name:
            alias = cls.model_fields[info.field_name].alias or info.field_name
            validate_native_formats(value, previous_value(info, "chrome", alias))
        return value

    title_text: str = Field(
        default="",
        alias="titleText",
        title="Title",
        description="Empty leaves echartsOptions.title exactly as authored.",
    )
    legend_show: bool = Field(
        default=True,
        alias="legendShow",
        title="Show legend",
        description="Unchecking hides the legend, regardless of echartsOptions.",
    )
    legend_position: Literal["top", "bottom", "left", "right"] | None = Field(
        default=None,
        alias="legendPosition",
        title="Legend position",
        description=(
            "Unset leaves echartsOptions.legend's own position (or "
            "ECharts' default) untouched."
        ),
        json_schema_extra={
            "x-control": "select",
            "x-options": ["top", "bottom", "left", "right"],
        },
    )
    tooltip_trigger: Literal["item", "axis"] | None = Field(
        default=None,
        alias="tooltipTrigger",
        title="Tooltip trigger",
        description=(
            "Unset leaves echartsOptions.tooltip's own trigger (or "
            "ECharts' default) untouched."
        ),
        json_schema_extra={
            "x-control": "select",
            "x-options": ["item", "axis"],
        },
    )
    tooltip_template: str = Field(
        default="",
        alias="tooltipTemplate",
        title="Tooltip template",
        description=(
            "A Handlebars template for the tooltip's text, the syntax deck.gl "
            "tooltips use. It sees the hovered item's ECharts params "
            "(`seriesName`, `name`, `value`, `data`, `percent`, `marker`, ...) "
            "and `items`, every item under the pointer for an axis trigger: "
            '`{{marker}} {{seriesName}}: {{formatNumber value ",.2f"}}` or '
            "`{{name}}\\n{{#each items}}{{marker}} {{seriesName}}: {{value}}\\n"
            "{{/each}}`. Helpers: `formatNumber value d3-format`, "
            "`formatDate value d3-time-format` (e.g. `%b %Y`, not `MMM YYYY`), "
            "`default value fallback`. Plain "
            "text, not HTML. Empty leaves the tooltip's own `formatter` (or "
            "none) untouched."
        ),
        json_schema_extra={"x-control": "code", "x-language": "handlebars"},
    )
    x_axis_name: str = Field(
        default="",
        alias="xAxisName",
        title="X axis name",
        description="Empty leaves the axis's own `name` (or none) untouched.",
    )
    x_axis_rotate: int = Field(
        default=0,
        ge=-90,
        le=90,
        alias="xAxisRotate",
        title="X axis label rotation (°)",
        description=(
            "0 keeps the axis's own `axisLabel.rotate`; without one, Canvas may "
            "wrap, rotate or truncate category labels to fit. A non-zero value "
            "sets the rotation and turns that automatic layout off."
        ),
    )
    x_axis_format: str = Field(
        default="",
        alias="xAxisFormat",
        title="X axis label format",
        description=(
            'An ECharts axisLabel formatter template, e.g. "{value} kg". Empty '
            "leaves the axis's own `axisLabel.formatter` (or none) untouched."
        ),
    )
    y_axis_name: str = Field(
        default="",
        alias="yAxisName",
        title="Y axis name",
        description="Empty leaves the axis's own `name` (or none) untouched.",
    )
    y_axis_rotate: int = Field(
        default=0,
        ge=-90,
        le=90,
        alias="yAxisRotate",
        title="Y axis label rotation (°)",
        description=(
            "0 keeps the axis's own `axisLabel.rotate`; without one, Canvas may "
            "wrap, rotate or truncate category labels to fit. A non-zero value "
            "sets the rotation and turns that automatic layout off."
        ),
    )
    y_axis_format: str = Field(
        default="",
        alias="yAxisFormat",
        title="Y axis label format",
        description=(
            'An ECharts axisLabel formatter template, e.g. "{value} kg". Empty '
            "leaves the axis's own `axisLabel.formatter` (or none) untouched."
        ),
    )


class EchartsControls(MetricFormatInheritanceControls):
    """Controls for the ``echarts`` widget (a chart from a raw ECharts option).

    Not modeled field-by-field: ``echartsOptions`` is a near-raw ECharts
    ``option`` edited as JSON, with ``$bind`` markers splicing in the queried
    data. The query itself is the standard ``dataBinding``.

    ``chartType``/``customize`` are an optional structured layer on top:
    when ``chartType`` is set, the frontend replaces `option.series` with one
    generated series per ``dataBinding`` metric (styled per ``customize``).
    Leaving ``chartType`` unset ("Custom") keeps ``echartsOptions.series``
    fully authoritative, including mixed-series or non-Cartesian (e.g. pie)
    shapes the structured layer doesn't cover.

    ``chrome`` is a second, independent structured layer — title, legend,
    tooltip, and axis labels — each leaf optional and applying (or not)
    regardless of ``chartType``. See ``EchartsChrome`` for its own
    leaf-by-leaf precedence.
    """

    model_config = ConfigDict(populate_by_name=True)

    field_order: ClassVar[list[str]] = [
        "dataBinding",
        "echartsOptions",
        "chartType",
        "customize",
        "chrome",
        "inheritMetricFormats",
    ]

    @field_validator("echarts_options")
    @classmethod
    def _no_javascript(
        cls, options: dict[str, Any], info: ValidationInfo
    ) -> dict[str, Any]:
        if found := javascript_functions(options):
            raise ValueError(
                f"{found[0]} is a JavaScript function, which a JSON option "
                f"cannot carry; {FUNCTION_ALTERNATIVES}"
            )
        if format_rules_apply(info):
            previous = previous_value(info, "echartsOptions")
            validate_template_formats(options, previous)
            validate_native_formats(options, previous)
        return options

    data_binding: DataBinding = Field(
        alias="dataBinding",
        title="Data",
        description=(
            "The query whose rows the ECharts option's $bind markers read. "
            "With `timeGrain` `P1M`, new category axes display months as "
            "`Jan 2003` by default, while row values for templates and orderBy "
            "remain `YYYY-MM`. Do not add an axis formatter just to name months."
        ),
    )
    echarts_options: dict[str, Any] = Field(
        default_factory=dict,
        alias="echartsOptions",
        title="ECharts option",
        description=(
            "A near-raw ECharts 6 `option` object "
            "(https://echarts.apache.org/en/option.html). Anywhere a literal "
            "value would normally go, use a $bind marker to splice in the "
            'queried data or a theme token: {"$bind": {"source": "metric", '
            '"alias": "<metric name>"}} or {"source": "dimension", "alias": '
            '"<column name>"}} yields one array of that column\'s values (add '
            '"single": true to unwrap a single-row value); {"$bind": {"source": '
            '"records", "fields": {"name": "<col>", "value": "<col>"}}} yields '
            "an array of {name, value} objects (e.g. for pie series data; a "
            'dotted key such as "label.fontSize" nests); {"$bind": {"source": '
            '"tuples", "fields": ["<col>", "<col>", ...]}} yields one array per '
            "row, for series whose data items are arrays (themeRiver, "
            "candlestick, boxplot, heatmap); and "
            '{"$bind": {"source": "theme", "token": "<token>"}} yields a Superset '
            "theme value. The $bind wrapper is required. Function-valued "
            "options are not allowed; where ECharts takes a formatter function "
            '(`formatter`, `valueFormatter`) use {"$template": "<Handlebars>"} '
            "(see `chrome.tooltipTemplate` for the syntax) or an ECharts "
            "template string. Numbers in series labels, tooltips and value "
            "axis labels show in the saved format of the metric a series is "
            "bound to, when it has one, and otherwise in Superset's default "
            "number format (e.g. `3.92M`); `{c}` in a template string and "
            "`{value}` in an axis label template always use the default. For "
            "another format use a `$template` with `formatNumber`. Features "
            "new in ECharts 6 are available: a "
            "beeswarm is a scatter on a category axis with `jitter` and "
            "`jitterOverlap: false`, and an axis takes `breaks` to skip a "
            "value range."
        ),
        json_schema_extra={
            "x-control": "code",
            "x-language": "json",
            "x-spec-dialect": "echarts",
            # The Inspector's JSON tab already edits the whole `node.props`
            # record as text — including this field — so a second, redundant
            # raw-JSON box in the Form tab just duplicates it. Hidden there;
            # still fully editable via the JSON tab (or `chartType`/
            # `customize` for what those manage).
            "x-hidden-in-form": True,
        },
    )
    chart_type: Literal["bar", "line", "scatter"] | None = Field(
        default=None,
        alias="chartType",
        title="Chart type",
        description=(
            "Renders a structured chart — one series per dataBinding metric — "
            "layered on top of echartsOptions. Leave unset ('Custom') to use "
            "echartsOptions exactly as authored, including mixed-series or "
            "non-Cartesian (e.g. pie) configurations. Pie isn't offered here: "
            "its data shape (one series, categories as data points) doesn't "
            "match the one-series-per-metric model this picker drives."
        ),
        json_schema_extra={
            "x-control": "select",
            "x-options": ["bar", "line", "scatter"],
        },
    )
    customize: EchartsCustomization = Field(
        default_factory=EchartsCustomization,
        title="Customize",
        description="Per-series color, visibility, and display-name overrides.",
    )
    chrome: EchartsChrome = Field(
        default_factory=EchartsChrome,
        title="Chrome",
        description="Structured title, legend, tooltip, and axis label overrides.",
    )


class FilterSelectControls(SourceControls):
    """Controls for the ``filter.select`` widget (a value/multi-select
    dashboard filter).

    Deliberately not a ``dataBinding`` — a filter has no metrics, just a
    target column on one dataset or semantic view. The source enums (every
    dataset or semantic view the caller can view) and ``column``'s enum (the
    source's own columns or dimensions, populated once a source is set) are
    populated dynamically — see ``FilterSelect.enrichers``.
    """

    dataset_id: SourceId = Field(
        default=None,
        alias="datasetId",
        title="Dataset ID",
        description=(
            "Numeric id of the dataset this filter targets. Set this or semanticViewId."
        ),
        json_schema_extra=_dynamic_no_default,
    )
    semantic_view_id: SourceId = Field(
        default=None,
        alias="semanticViewId",
        title="Semantic view ID",
        description=(
            "Numeric id of the semantic view this filter targets, from "
            "list_semantic_views. Set this or datasetId."
        ),
        json_schema_extra=_dynamic_no_default,
    )
    # Defaulted even though a real filter needs one:
    # the control panel posts control_values as the author fills fields in,
    # and until a dataset is chosen there's no `column` value to send at
    # all. Without a default, validating that partial payload would raise
    # on the *missing* field, `Widget.get_control_schema` would swallow that
    # and fall back to `parsed=None`, and the column enricher would never
    # see the source it needs to populate this very field's `enum` —
    # i.e. picking a dataset would never turn `column` into a working
    # dropdown. `min_length=1` keeps an explicit empty value invalid at
    # commit time (`validate_control_values`), since Pydantic only checks
    # defaults against a field's validators when asked to, not on every
    # validate() (see `validate_default` if that ever needs to change).
    column: str = Field(
        default="",
        min_length=1,
        title="Column",
        description="The column (or semantic dimension) this filter constrains.",
        json_schema_extra={
            "x-dynamic": True,
            "x-dependsOn": ["datasetId", "semanticViewId"],
        },
    )
    # Both hidden from the generated Form (see `x-hidden` in `buildUiSchema`):
    # a raw string-list "Add one at a time" control is more clutter than help
    # for what's meant to be an edge case, not the primary way to configure a
    # filter. Still real fields — present in the schema/JSON tab and fully
    # functional — just not offered as a first-class Form control.
    options: list[str] = Field(
        default_factory=list,
        title="Options",
        description=(
            "Optional static list of selectable values. Leave empty to query "
            "the target column's own distinct values at render time instead."
        ),
        json_schema_extra={"x-hidden": True},
    )
    default_selection: list[str] = Field(
        default_factory=list,
        alias="defaultSelection",
        title="Default selection",
        description=(
            "Starting selection, applied once the first time this filter "
            "renders with no live viewer selection yet."
        ),
        json_schema_extra={"x-hidden": True},
    )
    multiple: bool = Field(
        default=True,
        title="Multiple values",
        description="Whether a viewer can pick more than one value.",
    )
    exclude: bool = Field(
        default=False,
        title="Exclude selected values",
        description=("Filter out the selected values instead of keeping only them."),
    )


def parse_time_range(value: str) -> str:
    """``value`` if Explore can resolve it as a time range, else ``ValueError``.

    Checked where the range is written, so an unresolvable or reversed range is
    refused up front instead of failing every query the filter reaches.
    """
    # pylint: disable=import-outside-toplevel
    from marshmallow import ValidationError as MarshmallowValidationError

    from superset.utils.date_parser import get_since_until

    try:
        since, until = get_since_until(time_range=value)
        if (
            since is not None
            and until is not None
            and (since.utcoffset() is None) != (until.utcoffset() is None)
        ):
            raise ValueError("Time range bounds must both include or omit an offset")
    except (MarshmallowValidationError, ValueError, TypeError, OverflowError) as ex:
        detail = (
            " ".join(str(message) for message in ex.messages)
            if isinstance(ex, MarshmallowValidationError)
            and isinstance(ex.messages, list)
            else str(ex)
        )
        raise ValueError(f"{value!r} is not a valid time range: {detail}") from ex
    return value


class FilterTimeRangeControls(SourceControls):
    """Controls for the ``filter.time_range`` widget, a time range filter on
    one temporal column of a dataset or semantic view, or on every saved
    chart's own time column when no source and column are set, as a
    dashboard's time range filter works. The source and ``column`` are
    enriched as for ``filter.select``, with only the source's temporal
    columns or dimensions offered."""

    # No source is the global form, so the one-source schema does not apply.
    model_config = ConfigDict(populate_by_name=True, json_schema_extra=None)

    dataset_id: SourceId = Field(
        default=None,
        alias="datasetId",
        title="Dataset ID",
        description=(
            "Numeric id of the dataset this filter targets. Set this or "
            "semanticViewId, or leave both and `column` out for a range that "
            "reaches every saved chart's own time column instead."
        ),
        json_schema_extra=_dynamic_no_default,
    )
    semantic_view_id: SourceId = Field(
        default=None,
        alias="semanticViewId",
        title="Semantic view ID",
        description=(
            "Numeric id of the semantic view this filter targets, from "
            "list_semantic_views. Set this or datasetId."
        ),
        json_schema_extra=_dynamic_no_default,
    )
    # Defaulted for the same reason as `FilterSelectControls.column`.
    column: str = Field(
        default="",
        title="Column",
        description=(
            "The temporal column (or semantic dimension) this filter constrains."
        ),
        json_schema_extra={
            "x-dynamic": True,
            "x-dependsOn": ["datasetId", "semanticViewId"],
        },
    )
    default_time_range: str = Field(
        default="",
        alias="defaultTimeRange",
        max_length=255,
        title="Default time range",
        description=(
            "Starting range, applied the first time this filter renders, such "
            "as `Last month`, `Last quarter` or `2024-01-01 : 2024-07-01`. "
            "Empty means no range."
        ),
    )

    @field_validator("default_time_range")
    @classmethod
    def _resolvable_default(cls, value: str) -> str:
        return parse_time_range(value) if value else value

    @model_validator(mode="after")
    def _one_source(self, info: ValidationInfo) -> FilterTimeRangeControls:
        # Overrides the parent's check, so it repeats the rest of it.
        if info.context and info.context.get(PARTIAL_VALUES):
            return self
        if self.dataset_id is not None and self.semantic_view_id is not None:
            raise ValueError("Set at most one of datasetId or semanticViewId")
        if self.semantic_selection_version is not None and self.dataset_id:
            raise ValueError("semanticSelectionVersion only applies to a semantic view")
        return self


class FilterBarControls(BaseModel):
    """Controls for the ``filter.bar`` widget — an arranging container for
    ``filter.*`` children, with markdown for section titles; it holds no data
    of its own."""

    model_config = ConfigDict(populate_by_name=True)

    orientation: Literal["horizontal", "vertical"] = Field(
        default="horizontal",
        title="Orientation",
        description="Whether filters lay out side by side or stacked.",
    )
    apply_mode: Literal["immediate", "manual"] = Field(
        default="immediate",
        alias="applyMode",
        title="Apply",
        description=(
            "`immediate` applies each filter as it changes. `manual` shows "
            "Apply and Clear all buttons and applies the bar's filters "
            "together when Apply is pressed, as a dashboard's filter bar does; "
            "default values still apply when the canvas opens. Leave a row of "
            "the bar free for the buttons."
        ),
    )


class TabsControls(BaseModel):
    """Controls for the ``tabs`` container; its tabs are its children."""

    model_config = ConfigDict(populate_by_name=True)


class TabControls(BaseModel):
    """Controls for a ``tab`` inside ``tabs``."""

    model_config = ConfigDict(populate_by_name=True)

    title: str = Field(
        default="",
        title="Title",
        description="The tab's label.",
    )


class GroupControls(BaseModel):
    """Controls for a ``group``: a container with its own grid."""

    model_config = ConfigDict(populate_by_name=True)

    title: str = Field(
        default="",
        title="Title",
        description="Optional heading shown above the group.",
    )
