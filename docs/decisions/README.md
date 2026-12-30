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

# Architecture decisions

Use a decision record for a design choice whose rationale matters across
multiple call sites or layers. State the invariant near the code and link
directly to the record. In the record, describe the choice and its trade-offs
and link to the originating PR and regression tests.

## ECharts

- [Time-series category axis ordering](echarts-category-axis-ordering.md)

## Chart persistence

- [Chart query-definition writes](chart-query-write-consistency.md)

## Dashboard persistence

- [Dashboard metadata merge locking](dashboard-metadata-merge-locking.md)

## MCP

- [Responses after a chart or dashboard write](mcp-post-commit-responses.md)
