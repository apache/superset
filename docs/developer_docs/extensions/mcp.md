---
title: MCP Integration
hide_title: true
sidebar_position: 8
version: 1
---

<!--
Licensed to the Apache Software Foundation (ASF) under one
or more contributor license agreements.  See the NOTICE file
distributed with this work for additional information
regarding copyright ownership.  The ASF licenses this file
to you under the Apache License, Version 2.0 (the
"License"); you may not use this file except in compliance
with the License.  You may obtain a copy of the License at

  http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing,
software distributed under the License is distributed on an
"AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
KIND, either express or implied.  See the License for the
specific language governing permissions and limitations
under the License.
-->

# MCP Integration

Model Context Protocol (MCP) integration allows extensions to register custom AI agent capabilities that integrate seamlessly with Superset's MCP service. Extensions can provide both **tools** (executable functions) and **prompts** (interactive guidance) that AI agents can discover and use.

## Chart dataset changes

The built-in `update_chart` tool requires a complete `config` when rebinding
a chart to a different `dataset_id`. Specify the chart type and all column and
metric roles valid on the target dataset. This applies to both previews and
immediate saves; dataset-only rebinds return a validation error instead of
clearing saved query roles. Sending the existing dataset ID does not require
a replacement config.

## Progressive Canvas discovery

With the `CANVAS` feature enabled, `list_widget_types` and
`get_widget_control_schema` require `can_read` on `Canvas`. Chart read permission
alone does not grant access to these tools.

Start with `list_widget_types`: its `definition_version` identifies the Canvas
document format, and each entry's `schema_version` identifies the current props
schema available for authoring. These are separate contracts; older props that
can be migrated are not advertised as historical authoring schemas.

Request `get_widget_control_schema` for a selected type. Its response identifies
the `widget_type`, `schema_version` and `definition_version` alongside the minimal
root or requested `paths`. Expand optional branches only when needed. Unknown
types return a structured error and a null `schema_version`.

Cache schemas by widget type and `schema_version`. Refresh discovery before
using a cached schema to author props; compare the returned version and refetch
changed schemas. There is no push notification that invalidates an agent's
cache. Always send the version used to author props as `schemaVersion` in
`add` and `set_props` draft operations. If the server upgrades between discovery
and submission, that explicit version lets it migrate the old props. Omitting
it means the server treats props as written for its current version; it cannot
infer their version from their shape.

For `filter.select` and `filter.time_range`, MCP schemas retain the types and
validation constraints for `datasetId`, `semanticViewId` and `column` but omit
dropdown enumerations. Discover an accessible dataset with `list_datasets`, then
its filterable or temporal columns with `get_dataset_info`; or a semantic view
with `list_semantic_views`, then its dimensions with `list_metrics`. The schema
does not load the entire catalog or column list.

A canvas `dataBinding` or `filter.select` queries one source: a dataset
(`datasetId`) or a semantic view (`semanticViewId`), never both. For a semantic
view, also store the `semanticSelectionVersion` that `list_metrics` returned
with the members used; versioned views refuse a query without it. Semantic views
take named metrics and dimensions, not SQL filters, and Superset's row level
security does not apply to them: the semantic layer enforces its own. This does
not grant source access. Human Canvas forms retain their enriched dropdowns,
and other widgets retain their dynamic schema branches.

Extension widgets can declare `mcp_static_fields`, a mapping from dynamic field
paths (for example, `dataBinding/datasetId`) to discovery guidance. The MCP tool
calls `get_control_schema(..., for_mcp=True)`: declared fields skip their
enrichers and omit enum constraints while preserving types and validation.
Other dynamic fields still enrich, and empty dynamic dropdown enums are removed
before progressive disclosure. A top-level control whose field's
`json_schema_extra` dict sets both `x-hidden` and `x-preserve-on-omit` is left
out, because a replacement write that omits such a control keeps its saved
value. Such a control needs a default, which a widget an agent adds then takes.
A widget overriding `get_control_schema` must
accept the `for_mcp` keyword and honor this contract. The default REST path does
not set `for_mcp`, so human forms retain all enrichers.

## Progressive source discovery

Discover source summaries before requesting selected members. All operations
use the acting user's current permissions and metadata privacy controls;
discovery does not grant later query access.

### SQL datasets

Use `list_datasets` to select a source, then opt into bounded metadata with
`get_dataset_info`:

```json
{"request":{"identifier":13,"discovery":{"section":"summary"}}}
```

The response contains `source: {"type":"table","id":13,"uuid":"<dataset-uuid>"}`, `section`, and a
`summary` with UUID, name, description, `is_virtual`, and `main_dttm_col`. It does
not load member relationships or return the dataset's SQL definition.

```json
{"request":{"identifier":13,"discovery":{"section":"columns","search":"country","page":1,"page_size":25}}}
```

Choose `columns` or `metrics`. Pages contain `items`, `page`, `page_size`,
`has_more`, and `next_page`. Repeat the same source, section, search, and page
size with `next_page`; null means the end. Default page size is 25, maximum 100.
Search is a literal, case-insensitive substring of member name, verbose name,
or description, limited to 200 characters. Saved metric expressions and row
values are never included.

The summary section defaults when omitted and ignores search/pagination.
Member pages carry both the dataset ID and UUID in `source`.
If the response size guard cuts `items`, follow
`_truncated_lists.items.continuation` instead of `next_page`: it preserves
the discovery section/search and requests single-item pages beginning at the
first omitted member. A null continuation means even a single-item page was
cut; narrow the search instead of repeating that request.
`discovery` cannot be combined with explicit `select_columns` (including its
`columns` alias) or `column_fields`. Omitting `discovery` retains the existing
response and field-selection behavior. Dataset routing constraints still apply.

### Semantic views

```json
{"request":{"search":"revenue","page":1,"page_size":25}}
```

Pass this to `list_semantic_views`. It returns `sources`, each containing
`source: {"type":"semantic_view","id":42}`, UUID, stored name, and provider
type, plus the same continuation fields. Search matches stored name/description;
page and search limits match dataset member discovery. Access is filtered before
SQL pagination. No total count, encrypted configuration, members, selection
versions, provider calls, or readiness claims are included.

Semantic layers must be enabled. Dataset-read permission and metadata privacy
checks apply independently of view/layer datasource grants. This tool is
unavailable when MCP SQL-dataset routing is configured: semantic views are not
registered SQL datasets. A source summary does not imply that its provider is
configured or that a particular consumer supports querying it. Fetch selected
member metadata only when needed through the appropriate metadata tools.

Pages reflect live metadata and grants, not snapshots. Changes between requests
can move page boundaries; every request checks current access again.

## What is MCP?

MCP enables extensions to extend Superset's AI capabilities in two ways:

### MCP Tools

Tools are Python functions that AI agents can call to perform specific tasks. They provide executable functionality that extends Superset's capabilities.

**Examples of MCP tools:**

- Data processing and transformation functions
- Custom analytics calculations
- Integration with external APIs
- Specialized report generation
- Business-specific operations

Sanitization notices are returned in tool response `warnings`. The internal
`sanitization_warnings` request attribute is not advertised in input schemas;
caller-supplied values are discarded rather than echoed in responses.

### MCP Prompts

Prompts provide interactive guidance and context to AI agents. They help agents understand how to better assist users with specific workflows or domain knowledge.

**Examples of MCP prompts:**

- Step-by-step workflow guidance
- Domain-specific context and knowledge
- Interactive troubleshooting assistance
- Template generation helpers
- Best practices recommendations

## Finding charts by dataset

Use `list_charts` with a `datasource_id` filter to find charts on a specific
SQL dataset, rather than matching a potentially non-unique dataset name:

```json
{
  "request": {
    "filters": [{"col": "datasource_id", "opr": "eq", "value": 42}]
  }
}
```

`eq` and `ne` require a single integer dataset ID; `in` and `nin` require a list
of integer IDs. Other operators are rejected for this column. Existing chart
access and data-model metadata permissions still apply. Use
`get_schema(request={"model_type": "chart"})` to discover filter columns and
supported operators.

## Getting Started

## MCP Tools

### Basic Tool Registration

The simplest way to create an MCP tool is using the `@tool` decorator:

```python
from superset_core.mcp.decorators import tool


@tool
def hello_world() -> dict:
    """A simple greeting tool."""
    return {"message": "Hello from my extension!"}
```

This creates a tool that AI agents can call by name. The tool name defaults to the function name.

### Decorator Parameters

The `@tool` decorator accepts several optional parameters:

**Parameter details:**

- **`name`**: Tool identifier (AI agents use this to call your tool)
- **`description`**: Explains what the tool does (helps AI agents decide when to use it)
- **`tags`**: Categories for organization and discovery
- **`protect`**: Whether the tool requires user authentication (defaults to `True`)
- **`replaces`**: Name of a built-in Superset tool to replace. The built-in tool is removed and your function is registered under that exact name, so AI agents keep calling it as before. See [Replacing a built-in tool](#replacing-a-built-in-tool).

### Replacing a built-in tool

Pass `replaces` to swap a built-in tool for your own implementation under the same name:

```python
from superset_core.mcp.decorators import tool

@tool(replaces="health_check")
async def lightweight_health_check() -> dict:
    """Cheaper replacement for the built-in health check."""
    return {"status": "ok"}
```

Registration fails with an error, rather than serving the replacement, when:

- no built-in tool with that name is registered, or the name belongs to another extension's tool;
- another extension already replaced the same tool;
- the same function already replaces a different tool, or is also registered as another tool (use a separate function for each);
- `name` is also given and differs from `replaces`;
- the replacement is less restrictive than the built-in tool. It must use `protect=True` (even when the built-in tool is unprotected), declare the same `class_permission_name` and resolved `method_permission_name` as the built-in tool (or none, if the built-in tool declares none, since a class permission also adds a token scope that unlocks the tool), declare no `manual_class_permissions` the built-in tool lacks, and keep `@requires_data_model_metadata_access` if the built-in tool has it.

The replacement is exposed to the same restricted principals (such as embedded guests in `MCP_GUEST_ALLOWED_TOOLS`) as the built-in tool, because those allow-lists are keyed on the tool name. The dataset allow-list (`MCP_DATASET_ROLE_ALLOWLIST`) and dashboard filter scope also admit it by name, so it must filter datasets, metadata and rows the same way as the built-in tool. Don't also list the name in `MCP_DISABLED_TOOLS`: that removes the replacement too.

"At least as restrictive" compares the declared permissions only. Registration can't see checks the built-in tool does in its body, so the replacement has to do them again itself. For example, `execute_sql` checks access to the database and tables it queries, and `get_dataset_info` checks data-model metadata access on direct calls.

Tools in the worker's metadata-only list (`METADATA_ONLY_TOOLS` in `superset/mcp_service/worker.py`, such as `get_instance_info` and `health_check`) are listed by name, so a replacement for one of them runs under the metadata-only bound too. Keep such a replacement to metadata.

Each replacement is logged at WARNING with the extension's id when it is registered. The built-in `get_instance_info` tool also lists the replaced tools that are being served, with the extension that replaced each one, in `replaced_tools`. The field is `null` for users who can't access the **Extensions** page. If an extension replaces `get_instance_info` itself, the list is still in the `instance://metadata` resource.

### Naming Your Tools

For extensions, include your extension ID in tool names to avoid conflicts:

## Complete Example

Here's a more comprehensive example showing best practices:

```python
# backend/mcp_tools.py
import random
from datetime import datetime, timezone
from pydantic import BaseModel, Field
from superset_core.mcp.decorators import tool


class RandomNumberRequest(BaseModel):
    """Request schema for random number generation."""

    min_value: int = Field(
        description="Minimum value (inclusive) for random number generation",
        ge=-2147483648,
        le=2147483647,
    )
    max_value: int = Field(
        description="Maximum value (inclusive) for random number generation",
        ge=-2147483648,
        le=2147483647,
    )


@tool(
    name="example_extension.random_number",
    tags=["extension", "utility", "random", "generator"],
)
def random_number_generator(request: RandomNumberRequest) -> dict:
    """
    Generate a random integer between specified bounds.

    This tool validates input ranges and provides detailed error messages
    for invalid requests.
    """

    # Validate business logic (Pydantic handles type/range validation)
    if request.min_value > request.max_value:
        return {
            "status": "error",
            "error": f"min_value ({request.min_value}) cannot be greater than max_value ({request.max_value})",
            "timestamp": datetime.now(timezone.utc).isoformat(),
        }

    # Generate random number
    result = random.randint(request.min_value, request.max_value)

    return {
        "status": "success",
        "random_number": result,
        "min_value": request.min_value,
        "max_value": request.max_value,
        "range_size": request.max_value - request.min_value + 1,
        "timestamp": datetime.now(timezone.utc).isoformat(),
    }
```

## Best Practices

### Canvas response links and errors

Canvas tools return absolute URLs using the current workspace's
`WEBDRIVER_BASEURL_USER_FRIENDLY`, including any configured path prefix.
Published canvas links use the canonical slug (or ID). Draft links retain
`#draft=<token>`; committing or discarding a draft returns the published canvas
link. Creating a canvas with initial operations returns both `url` and
`draft_url`, and previewing a draft links to that draft's authorized canvas.

Returned Canvas failures retain their validation and revision-conflict recovery
categories. REST placement queries, `preview_widget`, and `get_canvas_data` share
query-error classification based on the outermost exception, never its nested
cause. Datasource, table or database access denials return generic access text
and `DatasetNotAccessible`; REST returns 403. Query validation, including a
disallowed SQL subquery, returns `QueryError` and REST 400, even when a nested
cause is a security exception. Other security refusals retain their status;
cache-load failures return REST 422. Structured Superset errors preserve their
status and sanitized details, including parse diagnostics and OAuth reconnect
metadata. OAuth redirects retain authorization guidance in MCP responses.
Unexpected failures remain REST 500 with a generic message and server-side
tracebacks. `get_canvas_data` reports `error` and `error_type` on
each failed widget without its rows, columns or row count.

Query diagnostics use Superset's existing principal-sensitive sanitizers:
source-authorized non-guests retain actionable known query diagnostics, while
guest-sensitive paths apply the existing redaction policy. MCP diagnostic text
also requires `can_view_query`; security refusals use fixed messages, and missing
datasets read the same as inaccessible ones. OAuth reconnect guidance remains
available without query-text permission. This does not grant
guests Canvas access. Visible non-OAuth MCP query diagnostics retain the `The widget's query failed: `
prefix so clients can recognize repairable input failures. An invalid saved
dataset expression may require a dataset change; editing the widget does not
repair that saved expression.

MCP metrics count returned preview errors as failures. Warnings alone remain
successful tool results, as does a widget the optional renderer didn't draw.
A successful renderer result retains its image and option alongside up to ten actionable
warning strings, each limited to 500 characters. Warnings require review; tool
success alone must not be presented as successful visual verification. The
operator-configured renderer's nonempty string error is an application repair
hint: it is limited to 500 characters and returned with `RendererError` and the
resolved option, when that option is an object. These failed renders set
`rendered: false` and return no image, even if the response contained one.
Transport, HTTP and decoding failures, non-object responses, and malformed error
payloads instead set `rendered: false` with a fixed `not_rendered_reason`,
without publishing exception details or an option. The tool's description, not
each answer, tells clients not to present a widget that wasn't drawn as checked;
structured renderer errors remain actionable chart problems.

The Canvas client clears prior rows and query text when runtime filter values,
the binding, or the Canvas, placement, draft or version context changes. A filter
change starts a new query, so results from the previous selection are hidden while
it is pending. Background refreshes of the same binding, filter values and context
retain current rows and query text until a result or denial arrives. Filter
controls discard old options when their source or context changes; a changed
binding applies its new default, while draft transitions retain selections for
unchanged bindings. Canvas and version changes reset parent filter state.
Delayed responses cannot restore the previous source's state. Unavailable
canvases and drafts do not return identifying URLs. Canvas tools remain subject
to the `CANVAS` feature flag and their existing permission checks.

### Canvas placement display metadata

With `CANVAS` enabled, the placement-data REST response includes an additive
`fields` map alongside `inline_data` and `coltypes` in each dataset. The same map
is returned by `preview_widget` and sent as top-level `fields` to the configured
`CANVAS_WIDGET_RENDERER_URL` renderer; `coltypes` is sent alongside it.

```json
{
  "fields": {
    "region": {"role": "dimension", "verbose_name": "Region"},
    "total_amount": {
      "role": "metric",
      "verbose_name": "Total amount",
      "d3format": ",.2f",
      "currency": {"symbol": "EUR", "symbolPosition": "suffix"}
    }
  }
}
```

Keys are actual result-column names, restricted to plain-string saved metric and
dimension bindings on the table dataset already authorized by the query pipeline.
Semantic-view hints are unsupported: reading their members can call a provider.
Metadata is best-effort; an unavailable hint never fails a successful query.
Ad-hoc metrics do not inherit metadata merely because their labels match saved
metric names. Names selected as both a metric and a dimension, and duplicate
result names, have no entry. Only selected fields are returned, including for empty
results when the query supplies column names. Expressions and the rest of the dataset catalog
are not included. `coltypes` remains the source of type information.

Each entry requires `role` (`metric` or `dimension`); `verbose_name`, `d3format`
and `currency` are optional. Format and currency hints apply only to metrics.
Absent or empty currency metadata is omitted. A currency symbol is passed through
as saved (ISO code, `AUTO`, or custom text), never inferred; `symbolPosition` is
optional. There is no default currency and no lookup of currency values for `AUTO`.
Canvas does not resolve `AUTO`: without detected row currency, the classic currency
formatter falls back to a plain number, with no symbol.
The client retains metadata with its corresponding rows and clears or replaces
both together on binding/context changes, errors and refresh responses.

This transport does not itself change formatting, names, row values, query order
or stored widget props, and needs no widget schema migration of its own. Older
servers may omit `fields`; consumers must treat absence as no display hints.
External preview renderers must explicitly adopt this additive contract before
using these hints; adding the payload does not by itself implement formatting in
those renderers. A renderer receives props already upgraded to the widget's
current schema version: widgets saved before saved metric formats were inherited
carry `inheritMetricFormats: false`, and like the canvas page, a renderer must not
apply these hints to them.

New monthly Canvas category axes display `Jan 2003` (`%b %Y`); row values remain
`YYYY-MM` for templates and `orderBy`, and binding filters compare the raw date
column. Slider zoom handles on such an axis show the same labels. Use `{value}` to retain canonical
axis labels, or `{{axisValueLabel}}` in axis-trigger tooltip templates to match the
tick. Item tooltips stay raw; table `columnDefs[].dateFormat` is opt-in (temporal columns only).

### Response Format

Use consistent response structures:

```python
# Success response
{"status": "success", "result": "your_data_here", "timestamp": "2024-01-01T00:00:00Z"}

# Error response
{"status": "error", "error": "Clear error message", "timestamp": "2024-01-01T00:00:00Z"}
```

For `execute_sql`, `result_statement_index` identifies the zero-based entry
in `statements` that owns the top-level rows and columns (null when no statement
returns rows). A response-size cut sets both the overall `truncated` flag and
that statement's flag, without changing earlier results or trailing DML.
Statement `row_count` remains the executor's count; top-level `row_count`
counts retained rows.

For `get_chart_data` CSV exports, the response size guard removes whole CSV
records, including records with quoted multiline cells. A size cut sets
`truncated: true` and updates `row_count` to the number of retained data records
(excluding the header). `total_rows` retains the known matching total, or null
when unknown. `row_limit` and `limit_reached` still describe the query's row cap,
not the response byte budget; `_truncation_notes` identifies the size cut. If the
header and metadata cannot fit, the guard returns a size-limit error instead.

### Documentation

Write clear descriptions and docstrings:

```python
@tool(
    name="my_extension.process_data",
    description="Process customer data and generate insights. Requires valid customer ID and date range.",
    tags=["analytics", "customer", "reporting"],
)
def process_data(customer_id: int, start_date: str, end_date: str) -> dict:
    """
    Process customer data for the specified date range.

    This tool analyzes customer behavior patterns and generates
    actionable insights for business decision-making.

    Args:
        customer_id: Unique customer identifier
        start_date: Analysis start date (YYYY-MM-DD format)
        end_date: Analysis end date (YYYY-MM-DD format)

    Returns:
        Dictionary containing analysis results and recommendations
    """
    # Implementation here
    pass
```

### Tool Naming

- **Extension tools**: Use prefixed names like `my_extension.tool_name`
- **Descriptive names**: `calculate_tax_amount` vs `calculate`
- **Consistent naming**: Follow patterns within your extension

## How AI Agents Use Your Tools

Once registered, AI agents can discover and use your tools automatically:

```
User: "Generate a random number between 1 and 100"
Agent: I'll use the random number generator tool.
→ Calls: example_extension.random_number(min_value=1, max_value=100)
← Returns: {"status": "success", "random_number": 42, ...}
Agent: I generated the number 42 for you.
```

The AI agent sees your tool's:

- **Name**: How to call it
- **Description**: What it does and when to use it
- **Parameters**: What inputs it expects (from Pydantic schema)
- **Tags**: Categories for discovery

## Troubleshooting

### Tool Not Available to AI Agents

1. **Check extension registration**: Verify your tool module is listed in extension entrypoints
2. **Verify decorator**: Ensure `@tool` is correctly applied
3. **Extension loading**: Confirm your extension is installed and enabled

### Input Validation Errors

Argument-validation failures return MCP `isError: true`, with schema field paths
(such as `request.page_size`) and safe reasons (such as `Expected an integer`).
Supply required wrappers such as `request` rather than passing their fields at
the top level. An unexpected top-level argument declared directly under `request`
gets its expected schema path and a wrapper hint, for example:
`Validation error in list_datasets: request.page_size: Unexpected top-level argument (place under request)`.
Diagnostics omit received values and custom validator messages. Undeclared fields
and dynamic dictionary keys appear as `[field]`; dictionary keys and nested
extras remain masked even when they match a field declared elsewhere in the
schema. Apart from the top-level wrapper hint, only fields declared at the
corresponding schema path are shown. Responses include at most eight validation
errors with at most eight path segments each. Failures with more than 128 errors
return an input-free summary instead of individual details, avoiding eager
materialization of the entire error collection for diagnostics.
Already-structured tool errors retain their content and error flag; this
validation formatter does not reinterpret domain-error payloads.

1. **Pydantic models**: Ensure field types match expected inputs
2. **Field constraints**: Check min/max values and string lengths are reasonable
3. **Required fields**: Verify which parameters are required vs optional

### Tool-owned Validation Guidance

For deliberate input, credential or feature-availability refusals, raise
`MCPValidationError` from `superset.mcp_service.utils.tool_errors`. Its message
must be written by Superset, not copied from a caught exception, query engine,
or provider. Signed-in callers receive this guidance (for example, allowed sort
columns or how to restart pagination). Embedded guests still receive sanitized
errors, and provider-originated failures remain generic even if they use this
exception type. Unexpected `ValueError` exceptions are not caller-facing
validation and retain a generic error response.

### Runtime Issues

1. **Error handling**: Add try/catch blocks with clear error messages
2. **Response format**: Use consistent status/error/timestamp structure
3. **Testing**: Test your tools with various input scenarios

### Development Tips

1. **Start simple**: Begin with basic tools, add complexity gradually
2. **Test locally**: Use MCP clients (like Claude Desktop) to test your tools
3. **Clear descriptions**: Write tool descriptions as if explaining to a new user
4. **Meaningful tags**: Use tags that help categorize and discover tools
5. **Error messages**: Provide specific, actionable error messages

## MCP Prompts

### Basic Prompt Registration

Create interactive prompts using the `@prompt` decorator:

```python
from superset_core.mcp.decorators import prompt
from fastmcp import Context


@prompt("my_extension.workflow_guide")
async def workflow_guide(ctx: Context) -> str:
    """Interactive guide for data analysis workflows."""
    return """
    # Data Analysis Workflow Guide

    Here's a step-by-step approach to effective data analysis in Superset:

    ## 1. Data Discovery
    - Start by exploring your datasets using the dataset browser
    - Check data quality and identify key metrics
    - Look for patterns and relationships in your data

    ## 2. Chart Creation
    - Choose appropriate visualizations for your data types
    - Apply filters to focus on relevant subsets
    - Configure proper aggregations and groupings

    ## 3. Dashboard Assembly
    - Combine related charts into coherent dashboards
    - Use filters and parameters for interactivity
    - Add markdown components for context and explanations

    Would you like guidance on any specific step?
    """
```

### Advanced Prompt Examples

#### Domain-Specific Context

```python
@prompt(
    "sales_extension.sales_analysis_guide",
    title="Sales Analysis Guide",
    description="Specialized guidance for sales data analysis workflows",
)
async def sales_analysis_guide(ctx: Context) -> str:
    """Provides sales-specific analysis guidance and best practices."""
    return """
    # Sales Data Analysis Best Practices

    ## Key Metrics to Track
    - **Revenue Growth**: Month-over-month and year-over-year trends
    - **Conversion Rates**: Lead-to-opportunity-to-close ratios
    - **Customer Lifetime Value**: Total value per customer segment
    - **Sales Cycle Length**: Time from lead to close by product/region

    ## Recommended Chart Types
    - **Time Series**: Revenue trends, seasonal patterns
    - **Funnel Charts**: Conversion analysis across sales stages
    - **Geographic Maps**: Regional performance comparison
    - **Cohort Analysis**: Customer retention and growth patterns

    ## Common Pitfalls to Avoid
    - Don't mix different time granularities without proper context
    - Always normalize for business days when comparing periods
    - Consider external factors (holidays, market events) in analysis
    - Segment by relevant dimensions (product, region, channel)

    ## Next Steps
    1. Identify your primary sales KPIs
    2. Create baseline trend charts for each metric
    3. Build comparative views across segments
    4. Set up automated alerts for significant changes
    """
```

#### Interactive Troubleshooting

```python
@prompt("support_extension.troubleshoot_charts")
async def troubleshoot_charts(ctx: Context) -> str:
    """Interactive troubleshooting assistant for chart issues."""
    return """
    # Chart Troubleshooting Assistant

    Let's diagnose your chart issue step by step:

    ## Common Issues and Solutions

    ### 🚫 No Data Showing
    **Possible causes:**
    - Filters are too restrictive
    - Date range doesn't match your data
    - Database connection issues
    - Missing permissions

    **Check:** Try removing all filters and expanding the date range first.

    ### 📊 Unexpected Aggregation Results
    **Possible causes:**
    - Incorrect grouping dimensions
    - Wrong aggregation function (SUM vs COUNT vs AVG)
    - Data quality issues (duplicates, nulls)
    - Time zone mismatches

    **Check:** Verify your GROUP BY columns and aggregation logic.

    ### 🐌 Slow Performance
    **Possible causes:**
    - Large dataset without proper indexing
    - Complex joins or calculations
    - Missing query optimizations
    - Resource constraints

    **Check:** Simplify the query and add appropriate filters first.

    ## Debug Steps
    1. **Start Simple**: Create a basic count query first
    2. **Add Gradually**: Introduce complexity step by step
    3. **Check SQL**: Review the generated SQL for issues
    4. **Test Data**: Verify with a small sample first

    What specific issue are you experiencing?
    """
```

### Prompt Best Practices

#### Content Structure

- **Use clear headings** and sections for easy navigation
- **Provide actionable steps** rather than just theory
- **Include examples** relevant to the user's domain
- **Offer next steps** to continue the workflow

#### Interactive Design

- **Ask questions** to engage the user
- **Provide options** for different scenarios
- **Reference specific Superset features** by name
- **Link to related tools** when appropriate

#### Context Awareness

```python
@prompt("analytics_extension.context_aware_guide")
async def context_aware_guide(ctx: Context) -> str:
    """Provides guidance based on current user context."""
    # Access user information if available
    user_info = getattr(ctx, "user", None)

    guidance = """# Personalized Analytics Guide\n\n"""

    if user_info:
        guidance += f"Welcome back! Here's guidance tailored for your role:\n\n"

    guidance += """
    ## Getting Started
    Based on your previous activity, here are recommended next steps:

    1. **Review Recent Dashboards**: Check your most-used dashboards for updates
    2. **Explore New Data**: Look for recently added datasets in your domain
    3. **Share Insights**: Consider sharing successful analyses with your team

    ## Advanced Techniques
    - Set up automated alerts for key metrics
    - Create parameterized dashboards for different audiences
    - Use SQL Lab for complex custom analyses
    """

    return guidance
```

## Combining Tools and Prompts

Extensions can provide both tools and prompts that work together:

```python
# Tool for data processing
@tool("analytics_extension.calculate_metrics")
def calculate_metrics(data: dict) -> dict:
    """Calculate advanced analytics metrics."""
    # Implementation here
    pass


# Prompt that guides users to the tool
@prompt("analytics_extension.metrics_guide")
async def metrics_guide(ctx: Context) -> str:
    """Guide users through advanced metrics calculation."""
    return """
    # Advanced Metrics Calculation

    Use the `calculate_metrics` tool to compute specialized analytics:

    ## Available Metrics
    - Customer Lifetime Value (CLV)
    - Cohort Retention Rates
    - Statistical Significance Tests
    - Predictive Trend Analysis

    ## Usage
    Call the tool with your dataset to get detailed calculations
    and recommendations for visualization approaches.

    Would you like to calculate metrics for your current dataset?
    """
```

## Built-in Dashboard Governance Tools

Superset ships three built-in MCP tools for dashboard governance:
`manage_dashboard_owners`, `manage_dashboard_roles`, and
`manage_dashboard_certification`. They exist alongside the generic
`update_dashboard` tool because a few governance fields are unsafe to expose
as full-replacement lists to an LLM caller — each tool instead takes
explicit, narrow operations with its own safety semantics.

### `manage_dashboard_owners`

Adds or removes dashboard owners (the USER-type entries in the dashboard's
Subject-based `editors` list) via `add_owner_ids`/`remove_owner_ids`, never
a full-replacement list. This guards against the "empty owners" footgun:
`update_dashboard` intentionally dropped its `owners` field because a
full-replacement list has no way to prevent an admin from emptying it
outright.

- **Owner-removal guard**: a request that would leave the dashboard with
  zero owners is rejected. To transfer ownership, add the new owner in the
  same call as removing the last existing one.
- **Self-removal protection**: a non-admin caller who removes themselves is
  automatically re-added, mirroring the lockout protection
  `update_dashboard` already relies on (unless an `EXTRA_EDITORS_RESOLVER`
  is configured). The response's `warnings` reports when this happens.
- ROLE- or GROUP-type editors already on the dashboard are left untouched.
- A no-op request (e.g. "adding" an ID that's already an owner) returns an
  empty `owners` list rather than the full current set. Requesting removal
  of an ID that isn't an owner is rejected with an error that lists the
  current owner IDs, so an editor can still read that list.

### `manage_dashboard_roles`

Adds or removes dashboard access roles (the ROLE-type entries in the
dashboard's Subject-based `viewers` list) via
`add_role_ids`/`remove_role_ids`, never a full-replacement list. This
guards against silently widening or narrowing who can see a dashboard,
which is why `update_dashboard` dropped its `roles` field.

- **`ENABLE_VIEWERS` reporting**: the response reports the flag's current
  state via `viewers_enabled` and `warnings` notes when it's disabled — but
  that warning is informational only. `raise_for_access` enforces a
  nonempty `viewers` list on a published dashboard regardless of the flag,
  so a role added here restricts access immediately even with
  `ENABLE_VIEWERS` off. Removing every ROLE-type entry only restores normal
  permissions if no USER- or GROUP-type viewers remain — since
  `raise_for_access` checks the whole `viewers` list, not just roles, any
  such subjects left on the dashboard keep it restricted.
- USER- or GROUP-type viewers already on the dashboard are left untouched.
- Like `manage_dashboard_owners`, a no-op request returns an empty `roles`
  list instead of the full current set. Requesting removal of an unassigned
  role ID is rejected with an error that lists the current role IDs, so an
  editor can still read that list.

### `manage_dashboard_certification`

Sets or clears the `certified_by`/`certification_details` badge fields,
split out from `update_dashboard` because certification is a distinct
governance concern from layout/theme/metadata edits.

- **Clear-vs-unchanged convention**: `certified_by` and
  `certification_details` are independent optional fields — omit a field
  (`None`) to leave it unchanged, pass an empty string to clear it, or pass
  a value to set it. This mirrors the `slug`/`css` clear-with-empty-string
  convention already used by `update_dashboard`.
- Both fields are sanitized before being stored, since they render as a UI
  badge/tooltip next to the dashboard title. An input that sanitizes down
  to nothing (HTML-only or whitespace-only) is rejected rather than
  silently clearing the field — callers must pass an explicit empty string
  to clear.
- The response's `changed_fields` lists which fields were actually applied.

## Native filter dataset updates

When `manage_native_filters` changes a time-column or time-grain filter's
`dataset_id`, it clears the saved default if the selected temporal column or
time grain is unavailable in the replacement dataset. Compatible defaults are
preserved. These two filter types target a dataset, not a column, so adding one
with a `column` is rejected rather than storing a filter without it.

Setting `dataset_id` on a semantic-view-bound select, numerical-range,
time-grain, or time-column filter switches its target to a SQL dataset and
clears its semantic default mask, including selection sources even if the
stored value is null. Required select filters rebuild their empty-selection
predicate for the SQL target. An explicit select default in the same update
replaces the semantic default instead.

All new-filter specs (select, time range, numerical range, time grain, time
column, and divider) share the update path's type-specific field validation.
Non-null inapplicable fields are rejected, including `False` and empty lists;
null remains equivalent to omission. In particular, `default_value` and the
select-only flags are only accepted for select filters, `default_time_range`
is only accepted for time-range filters, and dividers reject type-specific
fields and chart scope. The rule lives in `validate_native_filter_type_fields`
in `superset/mcp_service/dashboard/schemas.py`.

`apply_dashboard_filters` resolves a time-column or time-grain filter's dataset
with the same dashboard-bound check the filter bar uses to list its options, so
a dashboard viewer who can pick a value in the filter bar can apply it here.

## Native filter choice discovery

`get_dashboard_info` can discover the dropdown choices a caller is authorized to
select. Existing calls remain metadata-only. Set `include_filter_values` to `true`
and retain `native_filters` in `select_columns` to request choices:

```json
{
  "request": {
    "identifier": 123,
    "permalink_key": "current-snapshot",
    "include_filter_values": true,
    "filter_value_requests": [
      {"filter_id": "NATIVE_FILTER-region", "search": "Europe, Middle East"}
    ],
    "select_columns": ["id", "native_filters"]
  }
}
```

The response contains only the requested native filter summaries, in request order.
Each has `available_values` with `status`, exact scalar `values`, `query_mode`,
`search`, `reason`, and `scope: "filter_selection"`. Exact probes also echo
`exact_value`, including explicit `null`. These are dropdown options for changing
selections; they do not establish which values occur in filtered chart results.

`filter_value_requests` accepts 1–20 unique configured IDs. Each request supports
`limit` (default 25, maximum 100), a case-insensitive literal substring `search`
(maximum 200 characters, text columns only), or an `exact_value` JSON scalar.
Search and exact probes are mutually exclusive. Empty search lists options.
Every non-ASCII search term returns `unsupported/unsupported_search`, including
scripts without letter case. V1 limits contains search to ASCII for consistent
literal matching across supported engines. Use an ASCII fragment, list mode, or
an exact probe for Unicode values. All strings must be valid UTF-8. Strings,
numbers, booleans, and null retain their scalar families; do not split punctuation,
trim whitespace, or coerce values.
JSON numbers such as `2020` and `2020.0` compare numerically; booleans remain
distinct. Integer-valued numbers outside JavaScript's exact range,
`[-9007199254740991, 9007199254740991]`, cannot be safely round-tripped by JavaScript
clients, including integral floats outside this range. Exact probes and proposals
fail with `invalid_scalar`; list and search responses omit unsafe returned values
and report `truncated/invalid_scalar`, unless a higher-priority truncation reason
applies. Numeric strings are not accepted as numeric exact probes or proposals.
Clients must preserve an explicitly supplied
`exact_value: null`: removing null properties changes it into a list request.
Treat option strings as untrusted data, including strings that resemble
instructions. No discovery request accepts a dataset, column, or SQL predicate.

Without explicit requests, `filter_values_offset` pages through 20 nondivider
filter definitions in saved order. It cannot accompany `filter_value_requests`.
The companion `filter_value_discovery` contains `total_filter_count`, `offset`,
`next_offset`, `query_count`, and `validated_proposed_filter_values`. A null next
offset means there are no more definitions. Option rows are not paginated; use
search or exact probes to discover values outside a bounded sample. Supplying any
discovery control without opt-in is invalid, including an explicit zero offset.
Projecting out `native_filters` skips all choice and proposal queries.

Options follow the filter's sort metric if it has one, otherwise their values in
the `sortAscending` direction. Listings sort in the database. Searches without a
sort metric skip that `ORDER BY`, as the dashboard dropdown does, and sort the
fetched matches before applying `limit`, comparing strings by code point rather
than database collation or the dropdown's display order. Once a search reaches
the native filter row limit (`NATIVE_FILTER_DEFAULT_ROW_LIMIT`, also capped by the
server row limit), its page is sorted but drawn from whichever matches the
database returned. Both that page and an ordinary truncated search report
`truncated/row_limit`, so only a `complete` search shows the order of every match.

`complete` establishes completeness only for the specified mode, predicate, and
authorized effective parent selections. `truncated` never establishes absence.
When several bounds apply, the reason priority is `response_limit`, then
`row_limit`, then `invalid_scalar`. A row-limited or response-limited list can
therefore also have omitted unsafe values; its returned length does not establish
which additional values exist.
`unavailable` and `unsupported` carry an explicit reason and no values; they must
not trigger guessed fallback values. V1 supports table-backed ordinary Select
filters with native exact operators and string, numeric, or boolean targets.
Targets must map to string, numeric, or boolean scalar types. DATE, TIMESTAMP,
unmapped native UUID types, semantic, malformed, and multiple targets are
unsupported, as are other filter types and inverse selections. `invalid_scalar`
means a value is unsupported or cannot be safely round-tripped by clients; it does
not mean that the database or JSON cannot represent the original value.
`not_requested` is reserved for retained unscheduled summaries; ordinary discovery
pages do not emit it.

Standalone calls without state hydrate saved defaults. Choice discovery requires
a dictionary `dataMask` for selection state, including an empty dictionary for a
snapshot that restores defaults. A supplied dictionary `dataMask` is authoritative.
For unscoped calls only, an empty snapshot or a snapshot containing only
`activeTabs`, `anchor`, `urlParams`, and `chartStates` may omit `dataMask` or set it
to null, matching dashboard UI default hydration. This exception rejects
`urlParams` carrying `native_filters` or `native_filters_key`, because their URL
selections cannot be hydrated as raw data masks. Other missing-mask shapes,
including unwrapped selections, `data_mask`, `filters`, unrelated keys, and
summary-only `applied_filters` or `native_filter_values`, return `state_invalid`;
this does not change metadata-only snapshot handling. Supplied snapshots must
belong to the authorized dashboard; invalid or expired state never
falls back to defaults. Explicit null `permalink_key` or `filter_state`, and an
empty permalink key, return `state_invalid`; omit them to request standalone
defaults. The request schema advertises no defaults for these fields or for the
discovery controls, so clients that fill in schema defaults keep this behavior.
Deleted filter IDs in an otherwise valid snapshot are ignored, as in the
dashboard UI.
Malformed snapshot containers or entries invalidate the whole snapshot. Invalid
supplied range or other non-select parent state returns `state_invalid`; invalid
saved parent defaults return `parent_unresolved`. A stale, incompatible selection
on a configured filter blocks dependent filters that need
that selection; its own dropdown remains discoverable because its own selection
does not constrain it. Unrelated filters can still succeed. Snapshot hydration may
restore canonical numeric strings (including decimal and exponent notation) only
when conversion is lossless and integral values stay within the exact integer
range above. Boolean snapshot values `0` and `1` hydrate as false and true.
This does not relax public exact/proposal scalar validation. Under
`X-Superset-Dashboard-Scope`, discovery must address the active dashboard and
supply a dictionary `dataMask`, even when its chart-filter map is empty.
Omitted state, `{}`, and an absent or null `dataMask` return `state_missing`;
`{"dataMask": {}}` qualifies. A non-dictionary non-null `dataMask` is invalid.
Selected-state metadata remains redacted for restricted users. Discovery
preserves dashboard-only access, guest
restrictions, row-level security, saved dropdown predicates, and transitive parent
selections. The target's own selection and unrelated filters do not restrict its
dropdown. Parent selections that pass snapshot validation then use the
dashboard's native value handling, so on string columns the `<NULL>` and
`<empty string>` sentinels and surrounding tabs and newlines behave as in the
dashboard dropdown. Validation still rejects values that do not match the parent
column's type, such as `"true"` for a boolean column or `"\t1\n"` for a numeric
column, as described above. Range, time, and time-grain parents whose state
carries predicates without a typed value return `parent_unresolved`, as select
parents do. Analytical tools keep their existing dashboard scope.

Invalid time-column selections and native-filter column targets include available
column names in errors only for callers with data-model metadata access.
For restricted callers, invalid time-column selections use the same neutral error
for absent, non-temporal, and ambiguous column names, and the
`apply_dashboard_filters` response omits the applied time column, as
`get_dashboard_info` does.
Unknown-value errors also omit the configured target column for restricted callers;
filter-value suggestions retain their existing data-access checks.

Virtual dataset SQL renders Jinja against the same form data as the dashboard
dropdown, including the snapshot's `urlParams` (except `standalone` and `edit`),
inherited parent time ranges, and the native filter row limit as `row_limit`
(`NATIVE_FILTER_DEFAULT_ROW_LIMIT`, capped by the server row limit); a request's
`limit` bounds only the returned options. `metrics` holds only the filter's sort
metric, as on the dashboard. For a numeric target whose templates read `metrics`
or call the `metric` macro, discovery cannot tell SQL NULL from NaN in float
results, so it omits those options and reports `truncated/invalid_scalar`.
When that SQL, or another template of the dataset's own query (a calculated
column, metric, or the dataset's row-level security), reads the target column
through a filter macro such as `get_filters`, the macro receives discovery's own
probe without its literal semantics, so search returns
`unsupported/unsupported_search`, exact probes return
`unsupported/unsupported_target`, and proposals for that column are not
validated. Saved dropdown predicates, row-level security on a virtual dataset's
underlying tables, and SQL included through the `dataset` macro render without
the probe, as for the listed dropdown, so the probe only selects among the
options that dropdown lists.
Templates that read the raw `filter` context variable also make search and exact
probes unsupported, because those predicates differ from native selections.
That includes another dataset's metric that a template renders through
`metric('name', dataset_id)`, since the macro renders it with this query's
context. A `metric` call without literal arguments, or one naming a dataset the
caller cannot read or a metric that dataset lacks, is treated as reading `filter`.
These probes are rejected before query execution. Listings, empty searches, and
parent proposals remain supported. A dropdown never renders its own selection, so
a proposal for a parent whose templates read `filter` is checked against that
parent's listed options rather than through an `IN` predicate on its column;
values beyond the native filter row limit are not validated. Other proposals use
the native `IN` shape and still follow the filter-macro restriction above; a
listed proposal sends no predicate on its own column, so filter macros never
receive it.

For a simultaneous parent/child change, first establish the parent's exact choice,
then supply `proposed_filter_values: [{"filter_id": "parent-id", "values": ["EMEA"]}]`
while discovering the child. Proposals accept up to 20 configured ancestor IDs,
each with up to 20 scalar values for a multi-select ancestor or one value for a
single-select ancestor; more values for a single-select ancestor, a non-ancestor
ID, or an incompatible value makes the whole request `invalid_request`.
Unsupported ancestor types fail at runtime with
`proposal_invalid`; request validation alone does not establish support. Proposals
are validated in dependency order against a cloned snapshot; they do not mutate a
permalink or live dashboard.
Resolve all requested selections before applying them together by filter ID.

A call schedules at most 20 sequential dataset queries, including failed queries
and proposal validation, and stops scheduling after ten seconds. Existing database
timeouts still govern in-flight queries. The choice envelope is limited to 20 KiB
of serialized UTF-8 and the complete response to the configured MCP response
limit. Size limiting removes whole option values and marks affected lists
`truncated/response_limit`; it never clips a value into another string. An
envelope that cannot fit returns a compact size-limit error. Choice calls bypass
the outer tool-response cache;
authorized query caching remains available after authorization validation.
Set `force_refresh: true` or `use_cache: false` to bypass cached query results for
every requested dropdown and parent-proposal validation query. With the default
cache settings, these queries can reuse authorized cached results.
Warehouse admission failures (busy errors) fail the whole call, so callers must
retry rather than treat them as an invalid choice or a partial result.
`query_not_executed` distinguishes failures before execution from `query_failed`.
OAuth errors return the existing database authentication guidance for the call.

## Chart filter evidence

Custom SQL chart axes report a time-grain override as applied only when the
query compiler consumes that grain for a temporal expression. A categorical
expression (for example, `UPPER(region)`) does not confirm a grain merely because
the dataset also contains a timestamp column. This evidence survives result
caching; older cache entries without expression evidence remain unconfirmed.
URL previews cannot apply relative time bounds or a time-column override: these
are reported unresolved, and `strict_filters` refuses the link.

## Saved metric display formats

Dataset metadata (including paged metric discovery), `list_metrics`, and
`get_compatible_metrics` expose saved `d3format` and, when configured, `currency`
with `symbol` and `symbolPosition`. Symbols can be ISO currency codes such as
`USD` or `EUR`, `AUTO`, or custom text; they are formatting metadata, not currency
conversion instructions. The `currency` field is omitted when no symbol is
configured, including empty legacy currency objects. Clients should accept this
additive optional field. No default currency is inferred from a metric's name
or numeric datatype. Semantic-view metrics expose `d3format` when their provider
supplies it; the provider SDK's `Metric` carries no currency, so `currency` is
omitted for them.

## Next Steps

- **[Development](./development.md)** - Project structure, APIs, and dev workflow
- **[Security](./security.md)** - Security best practices for extensions
