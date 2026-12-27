---
title: Semantic provider query errors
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

# Semantic provider query errors

Providers can distinguish deliberately rejected query input from operational failures
by raising `superset_core.semantic_layers.errors.SemanticQueryRejectedError`.
Its `SemanticQueryErrorCode` accepts `UNSUPPORTED_QUERY`, `UNSUPPORTED_OFFSET`,
`UNSUPPORTED_GROUP_OTHERS_METRIC`, `INVALID_FILTER`, `INVALID_QUERY`, `UNRELATED_FIELDS`, `TIME_RANGE_REQUIRED`, `TIME_DIMENSION_REQUIRED`, `UNALIGNED_TIME_RANGE`, and `RESULT_LIMIT_EXCEEDED`. Unknown code strings normalize to
`INVALID_QUERY`. Do not pass provider diagnostics, SQL, or credentials as codes.

Use `UNSUPPORTED_GROUP_OTHERS_METRIC` when a provider cannot combine a selected
metric into the remaining-series bucket, such as an average or distinct count
computed from grouped results. Its guidance names the `Group remaining as "Others"` control
and suggests turning it off or choosing a sum, count, minimum, or maximum metric.
It does not change which aggregations the provider supports. Providers compatible
with older SDKs should fall back to `UNSUPPORTED_QUERY` when this enum member is
absent; the specific guidance requires both the updated SDK and host.

Use `UNRELATED_FIELDS` when the provider positively identifies that the selected
metrics, dimensions or filters can't be combined in one query because the
semantic model doesn't relate them, for example members of logical tables with
no relationship path, or metrics that reach a dimension by different join paths.
Its guidance says to remove a field or filter, or to chart the metrics
separately. Don't use it when the cause may be something the user can change in
place, such as an ambiguous time grain. Providers compatible with older SDKs
should feature-detect the enum member and keep their own refusal when it is
absent. The host compares this code by value, so a host paired with an older SDK
never fails on it.

Use `UNALIGNED_TIME_RANGE` when a range filter's bound falls inside a time period
the queried metrics can only answer whole, for example a mid-month start on a
metric that is only available by month. Comparing whole periods with such a bound
would silently drop or keep part of a period, so refuse instead. Its guidance asks
for a range on period boundaries, such as a calendar range, or no range. The
conformance kit accepts it as a refusal of a grained range leaf, alongside
`UNSUPPORTED_QUERY`, and not as a refusal of equality or membership. Feature-detect the enum member and fall back to `UNSUPPORTED_QUERY` when it
is absent; the host compares it by value.

Use `RESULT_LIMIT_EXCEEDED` when the requested rows lie past the most the
provider can retrieve for one query: the requested offset is beyond the
provider's retrieval ceiling, or the rows the result actually has (up to the
requested offset plus limit) extend past it. Don't refuse on the requested row
limit alone: Superset routinely sends large row limits, such as 50,000, for
results that are much smaller. Its guidance says the query asks for more rows
than the provider can return and suggests fewer rows, more filters, or an
earlier page. Raise it before returning any rows, when the window is known to
exceed the ceiling (for example from a reported row count); when the cap is
only discovered after rows were cut off, or the requested window cannot be
verified as complete, raise
`SemanticResultCompletenessError` instead. The host text does not include the provider's configured limit. Don't use
it for upstream timeouts or other execution failures. Providers compatible with
older SDKs should feature-detect the enum member and keep their own refusal when
it is absent. The host compares this code by value, so a host paired with an
older SDK never fails on it.

The host selects localized messages for these codes. Chart-data execution returns
HTTP 400 for typed rejections, including row-count and required comparison queries.
Embedded guests receive the existing generic error message. An unclassified failure
from provider execution returns HTTP 500 with generic text; a plain `ValueError`
is not evidence of invalid query input. Authentication, authorization, cancellation,
and worker timeout control exceptions keep their existing behavior.

`SemanticView.validate_selection_version` is a separate selection-boundary
check: it raises `ValueError` when a saved selection's version does not match.
Handle that specific call at the selection boundary. This does not make arbitrary
`ValueError` exceptions from provider execution deliberate query refusals.

During `get_table` and `get_row_count` execution, provider-raised
`SupersetTimeoutException` (previously HTTP 408),
`SupersetGenericDBErrorException` (previously HTTP 400), and
`SupersetTemplateParamsErrorException` (previously HTTP 400) now return generic
HTTP 500 responses. They are unclassified provider failures, not deliberate input
rejections. This does not change the passthrough for worker control timeouts
(`SoftTimeLimitExceeded`) or host `QueryObjectValidationError` subclasses.

Use this exception only for positively identified input validation failures in
`get_table`, `get_row_count`, and `get_values`. Do not translate conversion, transport, configuration,
or unexpected failures into it. Unknown codes are logged at warning level before they
normalize, so adapter typos stay visible. Existing providers remain import-compatible, but
must adopt the new core contract to receive actionable validation messages.
Deploy compatible core/host versions before adapters that import the new exception.
Discovery methods are outside this execution contract. `get_compatible_dimensions`
is inside it: the host calls it while mapping each chart query and refuses the
chart's own use of fields missing from its answer, and dashboard time ranges
on them. Dashboard column filters and cross-filters on those fields are skipped
and reported as rejected instead.

The host mapper converts invalid query selections and filter values rejected during
its validation and translation steps into `QueryObjectValidationError`, so
chart-data requests receive HTTP 400 instead of HTTP 500. This conversion does
not surround provider metadata discovery or query execution. Malformed timezone
metadata remains a server error rather than a query validation refusal.
This mapper boundary does not govern earlier schema loading: dimension discovery
can fail there with HTTP 400, while metric discovery failures in the mapper remain
HTTP 500.

An asynchronous totals-prerequisite query whose payload is marked FAILED fails
its task with that payload's error. It does not publish a cache key for dependent
contribution queries to read as if totals had been successfully cached.
Typed query validation failures also fail ordinary asynchronous chart tasks,
without publishing a cache key or retrying the rejected query synchronously.
Ordinary SQL engine errors retain their structured-error readback behavior.

Host-classified client errors (`QueryObjectValidationError` and subclasses) keep
their status. The shared SDK module also defines `SemanticResultCompletenessError`
with `incomplete` and `unverified` reasons; the host translates these into its
completeness validation error with fixed guidance. These errors remain HTTP 400
and guest-sanitized regardless of whether the provider raises the core or host
completeness type. Unclassified provider exceptions remain server faults.

Value suggestions use the same translation and HTTP classification for `get_values`,
with the route's documented `{"message": string}` error envelope. The host applies
search `LIKE` filters to string, large-string, string-view, and dictionary-encoded
text dimensions; numeric and temporal
suggestions use the sorted bounded page without that filter. Typed rejections log
the view, dimension, and closed rejection code without logging search text.
A failed search does not retry without its filter: typed rejections return HTTP 400
with host-owned guidance, and unclassified faults return HTTP 500 with generic text.
The semantic picker displays the sanitized HTTP 400 guidance and still accepts manual
values. Non-text suggestions are limited to the bounded page.
No failed result is cached. Completeness failures retain their existing HTTP 400
and guest-sanitized guidance.

Asynchronous chart-data execution preserves the same rejection/fault classification
and host-owned messages in worker failures. The subscriber-authorized task status
route returns HTTP 200 for a status read and includes the sanitized failure message;
that polling status is not the provider error's HTTP classification. The client uses
that message for ordinary query failures without another rejection-code mapping.
Completeness failures retain their separate closed-reason handling and fixed guidance.
