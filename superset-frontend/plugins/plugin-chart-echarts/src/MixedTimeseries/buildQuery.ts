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
  projectDimensionGrains,
  ensureIsArray,
  normalizeOrderBy,
  PostProcessingPivot,
  QueryFormData,
  QueryObject,
  isXAxisSet,
  getXAxisColumn,
} from '@superset-ui/core';
import {
  pivotOperator,
  renameOperator,
  flattenOperator,
  isTimeComparison,
  timeComparePivotOperator,
  rollingWindowOperator,
  timeCompareOperator,
  resampleOperator,
} from '@superset-ui/chart-controls';
import {
  retainFormDataSuffix,
  removeFormDataSuffix,
} from '../utils/formDataSuffix';

export default function buildQuery(formData: QueryFormData) {
  if (
    formData.datasource?.endsWith('__semantic_view') &&
    ('dimension_grains_b' in formData ||
      formData.extra_form_data_b?.dimension_grains !== undefined)
  ) {
    throw new Error(
      'Mixed charts share one dimension_grains map; dimension_grains_b is not supported.',
    );
  }
  const baseFormData = {
    ...formData,
  };

  const formData1 = removeFormDataSuffix(baseFormData, '_b');
  const formData2 = retainFormDataSuffix(baseFormData, '_b');

  const queryContexts = [formData1, formData2].map(fd =>
    buildQueryContext(fd, baseQueryObject => {
      const queryObject = {
        ...baseQueryObject,
        columns: [
          ...(isXAxisSet(formData)
            ? ensureIsArray(getXAxisColumn(formData))
            : []),
          ...ensureIsArray(fd.groupby),
        ],
        series_columns: fd.groupby,
        ...(isXAxisSet(formData) ? {} : { is_timeseries: true }),
      };

      const pivotOperatorInRuntime: PostProcessingPivot = isTimeComparison(
        fd,
        queryObject,
      )
        ? timeComparePivotOperator(fd, queryObject)
        : pivotOperator(fd, queryObject);

      const tmpQueryObject = {
        ...queryObject,
        time_offsets: isTimeComparison(fd, queryObject) ? fd.time_compare : [],
        post_processing: [
          pivotOperatorInRuntime,
          resampleOperator(fd, queryObject),
          rollingWindowOperator(fd, queryObject),
          timeCompareOperator(fd, queryObject),
          renameOperator(fd, queryObject),
          flattenOperator(fd, queryObject),
        ],
      } as QueryObject;
      // Preserve `order_desc` and `series_limit_metric` on the query object and
      // only normalize `orderby`. `normalizeOrderBy` strips those two fields from
      // its result, but the backend series-limit subquery reads `order_desc`
      // directly to pick the top-N series, so dropping it makes the sort
      // direction silently ignored for the displayed result. Mirrors the
      // single-query Timeseries chart's buildQuery.
      return [
        {
          ...tmpQueryObject,
          orderby: normalizeOrderBy(tmpQueryObject).orderby,
        },
      ];
    }),
  );

  const [a, b] = queryContexts.map(context => context.queries[0]?.extras);
  if (
    isXAxisSet(formData) &&
    a?.dimension_grains &&
    a.time_grain_sqla !== b?.time_grain_sqla
  ) {
    throw new Error('Mixed charts require one grain for the shared axis.');
  }
  return {
    ...queryContexts[0],
    queries: projectDimensionGrains(
      [...queryContexts[0].queries, ...queryContexts[1].queries],
      true,
    ),
  };
}
