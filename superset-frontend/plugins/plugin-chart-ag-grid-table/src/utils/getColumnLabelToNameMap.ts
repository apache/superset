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
import { ensureIsArray, isAdhocColumn, QueryMode } from '@superset-ui/core';
import { TableChartProps } from '../types';

/**
 * Map custom labels of adhoc (custom SQL) columns back to their SQL
 * expression. Query results are keyed by the label, but a cross-filter has
 * to name the expression for the receiving chart to be able to apply it.
 */
export default function getColumnLabelToNameMap(
  formData: TableChartProps['rawFormData'] | undefined,
): Record<string, string> {
  const columnLabelToNameMap: Record<string, string> = {};
  ensureIsArray(
    formData?.query_mode === QueryMode.Raw
      ? formData?.all_columns
      : formData?.groupby,
  ).forEach(col => {
    if (isAdhocColumn(col) && col.label && col.label !== col.sqlExpression) {
      columnLabelToNameMap[col.label] = col.sqlExpression;
    }
  });
  return columnLabelToNameMap;
}
