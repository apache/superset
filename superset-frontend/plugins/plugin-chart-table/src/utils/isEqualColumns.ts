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
import { isEqualArray, stringifyWithBigInt } from '@superset-ui/core';
import { TableChartProps } from '../types';

export default function isEqualColumns(
  propsA: TableChartProps[],
  propsB: TableChartProps[],
) {
  const a = propsA[0];
  const b = propsB[0];
  return (
    a.datasource.columnFormats === b.datasource.columnFormats &&
    a.datasource.currencyFormats === b.datasource.currencyFormats &&
    a.datasource.currencyCodeColumn === b.datasource.currencyCodeColumn &&
    a.datasource.verboseMap === b.datasource.verboseMap &&
    isEqualArray(
      (a.datasource.columns ?? []).map(col => col.column_name),
      (b.datasource.columns ?? []).map(col => col.column_name),
    ) &&
    isEqualArray(
      (a.datasource.metrics ?? []).map(metric => metric.metric_name),
      (b.datasource.metrics ?? []).map(metric => metric.metric_name),
    ) &&
    a.formData.tableTimestampFormat === b.formData.tableTimestampFormat &&
    a.formData.timeGrainSqla === b.formData.timeGrainSqla &&
    stringifyWithBigInt(a.formData.columnConfig || null) ===
      stringifyWithBigInt(b.formData.columnConfig || null) &&
    isEqualArray(a.formData.metrics, b.formData.metrics) &&
    isEqualArray(a.queriesData?.[0]?.colnames, b.queriesData?.[0]?.colnames) &&
    isEqualArray(a.queriesData?.[0]?.coltypes, b.queriesData?.[0]?.coltypes) &&
    a.queriesData?.[0]?.detected_currency ===
      b.queriesData?.[0]?.detected_currency &&
    stringifyWithBigInt(a.formData.extraFilters || null) ===
      stringifyWithBigInt(b.formData.extraFilters || null) &&
    stringifyWithBigInt(a.formData.extraFormData || null) ===
      stringifyWithBigInt(b.formData.extraFormData || null) &&
    stringifyWithBigInt(a.rawFormData.column_config || null) ===
      stringifyWithBigInt(b.rawFormData.column_config || null)
  );
}
