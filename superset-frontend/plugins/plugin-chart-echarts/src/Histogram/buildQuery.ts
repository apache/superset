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
import { buildQueryContext, ensureIsArray } from '@superset-ui/core';
import { histogramOperator } from '@superset-ui/chart-controls';
import { HistogramFormData } from './types';

export default function buildQuery(formData: HistogramFormData) {
  const { column, groupby = [], adhoc_filters } = formData;
  const columns = ensureIsArray(column);
  const hasHavingFilter = (adhoc_filters ?? []).some(
    (filter: { clause?: string }) => filter.clause === 'HAVING',
  );
  return buildQueryContext(formData, baseQueryObject => [
    {
      ...baseQueryObject,
      columns: [...groupby, ...columns],
      post_processing: [histogramOperator(formData, baseQueryObject)],
      metrics: hasHavingFilter
        ? [
            {
              expressionType: 'SQL' as const,
              sqlExpression: 'COUNT(*)',
              label: 'COUNT(*)',
            },
          ]
        : undefined,
    },
  ]);
}
