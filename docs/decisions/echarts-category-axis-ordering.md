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

# ECharts time-series category axis ordering

Introduced in [PR #36214](https://github.com/apache/superset/pull/36214).

## Context

ECharts draws a category axis in the order of the supplied data. Query rows
can arrive in arbitrary order, so a line can jump between categories that
should be adjacent. [Issue #35853](https://github.com/apache/superset/issues/35853)
shows the problem.

## Decision

- **Sort eligible category rows once, before building series and rebasing
  percent change.** The plotted series, stacked totals, legend, and initial
  percent-change baseline all derive from the same displayed order.
  Interactive rebasing uses that order too.
- **Choose one comparison mode for the whole column.** Integer, numeric,
  and lexicographic comparisons each impose a consistent order. Choosing a
  mode per pair can make comparisons non-transitive across mixed values.
- **Preserve order when it carries meaning.** Apply the default sort only
  to category axes outside Bar charts, which preserve source order. Honor
  explicit backend ordering by the x-axis or a metric, including descending
  sorts. Preserve row order when calculations or series extraction depend on it.
- **Recover a missing or unusable axis type from the selected dataset
  column's temporal metadata.** Follow the query's axis selection precedence
  so its type follows the selected column. Dashboard time grain controls
  formatting across charts and can apply independently of axis type.

## Implementation and regression coverage

- [Timeseries transform](../../superset-frontend/plugins/plugin-chart-echarts/src/Timeseries/transformProps.ts)
  and [transform tests](../../superset-frontend/plugins/plugin-chart-echarts/test/Timeseries/transformProps.test.ts)
- [Percent-change rebasing](../../superset-frontend/plugins/plugin-chart-echarts/src/Timeseries/percentChange.ts)
  and [rebasing tests](../../superset-frontend/plugins/plugin-chart-echarts/test/Timeseries/percentChange.test.ts)
- [Axis type fallback tests](../../superset-frontend/plugins/plugin-chart-echarts/test/Timeseries/Bar/xAxisTemporalFallback.test.ts)
- [Bar series source-order tests](../../superset-frontend/plugins/plugin-chart-echarts/test/Timeseries/Bar/transformProps.test.ts)
