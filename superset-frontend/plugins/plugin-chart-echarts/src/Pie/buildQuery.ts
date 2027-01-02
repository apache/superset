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
  isQueryFormMetric,
  QueryFormData,
} from '@superset-ui/core';
import { getContributionLabel } from './utils';

export default function buildQuery(formData: QueryFormData) {
  const { metric, sort_by_metric } = formData;
  const metricLabel = getMetricLabel(metric);

  return buildQueryContext(formData, baseQueryObject => {
    // The row limit keeps the largest groups, and one more row holds all the
    // others. That is what the series limit does for the series of a
    // time-series chart, so the query asks for it the same way: the dimensions
    // are the "series", ranked by the chart's metric.
    const rowLimit = Number(baseQueryObject.row_limit);
    const groupOthers =
      !!formData.group_others_when_limit_reached &&
      Number.isInteger(rowLimit) &&
      rowLimit > 0 &&
      ensureIsArray(baseQueryObject.columns).length > 0 &&
      isQueryFormMetric(metric);

    return [
      {
        ...baseQueryObject,
        ...(sort_by_metric && { orderby: [[metric, false]] }),
        ...(groupOthers
          ? {
              series_columns: baseQueryObject.columns,
              series_limit: rowLimit,
              series_limit_metric: metric,
              group_others_when_limit_reached: true,
              row_limit: rowLimit + 1,
            }
          : { group_others_when_limit_reached: false }),
        post_processing: [
          {
            operation: 'contribution',
            options: {
              columns: [metricLabel],
              rename_columns: [getContributionLabel(metricLabel)],
            },
          },
        ],
      },
    ];
  });
}
