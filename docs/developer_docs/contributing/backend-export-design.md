---
title: Shared backend export contract
draft: true
---

<!--
Licensed to the Apache Software Foundation (ASF) under one or more
contributor license agreements.  See the NOTICE file distributed with
this work for additional information regarding copyright ownership.
The ASF licenses this file to you under the Apache License, Version 2.0
(the "License"); you may not use this file except in compliance with
the License.  You may obtain a copy of the License at

    http://www.apache.org/licenses/LICENSE-2.0

Unless required by applicable law or agreed to in writing, software
distributed under the License is distributed on an "AS IS" BASIS,
WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
See the License for the specific language governing permissions and
limitations under the License.
-->

# Shared backend export contract

## Motivation

Chart exports and SQL Lab downloads share some CSV helpers, but their callers
still handle serialization and delivery in different places. CSV settings
have already diverged between streaming and materialized results, as
described in [#45347](https://github.com/apache/superset/issues/45347). Large
exports also need a path that can pass batches from the query to the output
without collecting the whole result in memory.

## Proposed boundary

Introduce one internal command for backend data downloads. Each caller
translates its existing request into a typed export request and keeps its
query authorization and query semantics. The command coordinates reading
the source, generating the file, and delivering it.

| Layer | Input | Output |
| --- | --- | --- |
| Export command | Source, format, filename, and source-specific options | A download artifact with filename, media type, and content |
| Format writer | Column definitions, export context, and tabular data | File bytes, exposed as chunks when the writer supports streaming |
| Delivery | Download artifact | The built-in HTTP response, or a job result for a future background delivery implementation |

The source adapter can expose an existing DataFrame or a lazy row iterator.
The streaming path must keep its iterator lazy through the writer and the
response. Storage sits behind background delivery and can use the existing
[`ExportStorage` interface](https://github.com/apache/superset/pull/43805).

## First implementation

Route the two SQL Lab CSV endpoints through the command. Keep the existing
DataFrame path and its `CSV_EXPORT` pandas options. Keep the streaming path
and its existing formatting options. The built-in direct download remains
the default. Each endpoint retains its API contract, authorization checks,
query limits, error handling, and file content.

Add characterization tests for both endpoints before migrating them. Cover
the default and configured encodings, filenames, headers, and CSV bytes.
Verify that the streaming path yields before reading the full result and
releases resources when the client disconnects.

## Follow-up

Migrate chart CSV next, including the existing decisions about post-processing
and multiple query results. Other backend data file formats can adopt the
command as their own migrations. Coordinate background CSV delivery and
download links with [#46613](https://github.com/apache/superset/pull/46613).
An operator-facing extension configuration belongs in the SIP discussion.

## Feedback requested

1. Is the command boundary between existing query authorization, file
   generation, and delivery in the right place?
2. Are the two SQL Lab CSV endpoints a useful first migration?
3. How should the delivery contract align with #46613?
