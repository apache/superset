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
import { semanticViewRawOrderby } from '@superset-ui/chart-controls';
import {
  buildQueryContext,
  DatasourceType,
  ensureIsArray,
  normalizeOrderBy,
  QueryFormData,
  QueryMode,
} from '@superset-ui/core';

// Same inference as the control panel: no explicit mode plus raw columns
// means raw records.
const isRawMode = (formData: QueryFormData) =>
  formData.query_mode === QueryMode.Raw ||
  (formData.query_mode !== QueryMode.Aggregate &&
    ensureIsArray(formData.all_columns).length > 0);

export default function buildQuery(formData: QueryFormData) {
  const isSemanticRaw =
    formData.datasource?.endsWith(`__${DatasourceType.SemanticView}`) &&
    isRawMode(formData);
  return buildQueryContext(formData, baseQueryObject => {
    const { orderby } = normalizeOrderBy(baseQueryObject);
    // Without an explicit mode the query keeps its metrics, and may order by
    // them.
    const hasMetrics = ensureIsArray(baseQueryObject.metrics).length > 0;
    return [
      {
        ...baseQueryObject,
        // A raw semantic-view query orders only by its columns, as in Table.
        orderby:
          isSemanticRaw && !hasMetrics
            ? semanticViewRawOrderby(orderby, baseQueryObject.columns)
            : orderby,
      },
    ];
  });
}
