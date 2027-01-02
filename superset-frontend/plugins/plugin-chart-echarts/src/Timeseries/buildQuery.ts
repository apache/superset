/**
 * Licensed to the Apache Software Foundation (ASF) under one
 * or more contributor license agreements.  See the NOTICE file
 * distributed with this work for additional information
 * regarding copyright ownership.  The ASF licenses this file
 * to you under the Apache License, Version 2.0 (the
 * "License"); you may not use this file except in compliance
 * with the License.  You may obtain a copy of the License at
 *
 *   http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing,
 * software distributed under the License is distributed on an
 * "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY
 * KIND, either express or implied.  See the License for the
 * specific language governing permissions and limitations
 * under the License.
 */
import {
  buildQueryContext,
  ensureIsArray,
  getMetricLabel,
  getXAxisColumn,
  isXAxisSet,
  normalizeOrderBy,
  PostProcessingPivot,
  QueryFormData,
  removeDuplicates,
} from '@superset-ui/core';
import {
  contributionOperator,
  extractExtraMetrics,
  flattenOperator,
  linearTrendOperator,
  isTimeComparison,
  pivotOperator,
  prophetOperator,
  renameOperator,
  resampleOperator,
  rollingWindowOperator,
  sortOperator,
  timeComparePivotOperator,
  timeCompareOperator,
} from '@superset-ui/chart-controls';
import { getTooltipOnlyMetrics } from '../utils/tooltip';

export default function buildQuery(formData: QueryFormData) {
  const { groupby } = formData;
  return buildQueryContext(formData, baseQueryObject => {
    /* the `pivotOperatorInRuntime` determines how to pivot the dataframe returned from the raw query.
       1. If it's a time compared query, there will return a pivoted dataframe that append time compared metrics. for instance:

                            MAX(value) MAX(value)__1 year ago MIN(value) MIN(value)__1 year ago
          city               LA                     LA         LA                     LA
          __timestamp
          2015-01-01      568.0                  671.0        5.0                    6.0
          2015-02-01      407.0                  649.0        4.0                    3.0
          2015-03-01      318.0                  465.0        0.0                    3.0

       2. If it's a normal query, there will return a pivoted dataframe.

                     MAX(value)  MIN(value)
          city               LA          LA
          __timestamp
          2015-01-01      568.0         5.0
          2015-02-01      407.0         4.0
          2015-03-01      318.0         0.0

     */
    // only add series limit metric if it's explicitly needed e.g. for sorting
    // and skip any already queried (e.g. as the scatter dot-size metric), as
    // duplicate metric labels make the query invalid.
    const queriedMetricLabels = new Set(
      (baseQueryObject.metrics || []).map(getMetricLabel),
    );
    const extra_metrics = extractExtraMetrics(formData).filter(
      metric => !queriedMetricLabels.has(getMetricLabel(metric)),
    );
    // metrics picked for the tooltip only: shown in the tooltip but never
    // drawn, skipping any that are already plotted
    const tooltip_only_metrics = getTooltipOnlyMetrics({
      plottedMetrics: baseQueryObject.metrics || [],
      tooltipMetrics: formData.tooltip_metrics,
    });

    // Only the pivot sees the tooltip-only metrics, so their columns (and,
    // with time comparison, their time-shifted columns) reach the chart.
    // Rolling, comparison and rename keep using the plotted metrics, so
    // tooltip-only values stay raw and the plotted series keep their names.
    // This includes a tooltip metric that is also the sort-only metric, which
    // still needs its time-shifted columns that the time comparison pivot
    // otherwise drops for the sort-only metric.
    const pivotQueryObject = {
      ...baseQueryObject,
      metrics: [...(baseQueryObject.metrics || []), ...tooltip_only_metrics],
    };

    const pivotOperatorInRuntime: PostProcessingPivot = isTimeComparison(
      formData,
      baseQueryObject,
    )
      ? timeComparePivotOperator(formData, pivotQueryObject)
      : pivotOperator(formData, pivotQueryObject);

    const columns = [
      ...(isXAxisSet(formData) ? ensureIsArray(getXAxisColumn(formData)) : []),
      ...ensureIsArray(groupby),
    ];

    const time_offsets = isTimeComparison(formData, baseQueryObject)
      ? formData.time_compare
      : [];

    // When comparing against prior periods, optionally keep each shifted series at
    // its full time range instead of truncating it to the main series' range.
    const time_compare_full_range =
      time_offsets.length > 0 && Boolean(formData.time_compare_full_range);

    return [
      {
        ...baseQueryObject,
        // a tooltip metric that is also the sort-only metric is queried once
        metrics: removeDuplicates(
          [
            ...(baseQueryObject.metrics || []),
            ...extra_metrics,
            ...tooltip_only_metrics,
          ],
          getMetricLabel,
        ),
        columns,
        series_columns: groupby,
        ...(isXAxisSet(formData) ? {} : { is_timeseries: true }),
        // todo: move `normalizeOrderBy to extractQueryFields`
        orderby: normalizeOrderBy(baseQueryObject).orderby,
        time_offsets,
        time_compare_full_range,
        /* Note that:
          1. The resample, rolling, cum, timeCompare operators should be after pivot.
          2. Resample must come before rolling so that imputed values are
             included in the rolling window calculation.
          3. Contribution must come before rename because it relies on the
             `__<time offset>` suffix to compute each time shift separately,
             and rename strips that suffix.
          4. the flatOperator makes multiIndex Dataframe into flat Dataframe
        */
        post_processing: [
          pivotOperatorInRuntime,
          resampleOperator(formData, baseQueryObject),
          rollingWindowOperator(formData, baseQueryObject),
          timeCompareOperator(formData, baseQueryObject),
          contributionOperator(formData, baseQueryObject, time_offsets),
          renameOperator(formData, baseQueryObject),
          sortOperator(formData, baseQueryObject),
          flattenOperator(formData, baseQueryObject),
          // todo: move prophet before flatten
          prophetOperator(formData, baseQueryObject),
          linearTrendOperator(formData, baseQueryObject),
        ],
      },
    ];
  });
}
