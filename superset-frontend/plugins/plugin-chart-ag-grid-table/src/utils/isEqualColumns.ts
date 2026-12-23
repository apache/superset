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
import { isEqual } from 'lodash-es';
import { TableChartProps } from '../types';
import getColumnLabelToNameMap from './getColumnLabelToNameMap';

const getDescriptions = (props: TableChartProps) => {
  const colnames = props.queriesData?.[0]?.colnames || [];
  const columns = props.rawDatasource?.columns || [];
  const metrics = props.rawDatasource?.metrics || [];

  return colnames.map((key: string) => {
    // Internal names of metrics expressed as percentages have a "%" prefix,
    // however, their storage locations are defined in rawDatasource.metrics using the original names.
    const metricLookupKey = key.startsWith('%') ? key.slice(1) : key;
    return (
      columns.find((item: { column_name: string }) => item.column_name === key)
        ?.description ??
      metrics.find(
        (item: { metric_name: string }) => item.metric_name === metricLookupKey,
      )?.description
    );
  });
};

export default function isEqualColumns(
  propsA: TableChartProps[],
  propsB: TableChartProps[],
) {
  const [a] = propsA;
  const [b] = propsB;

  const descA = getDescriptions(a);
  const descB = getDescriptions(b);

  // Every field below is read with optional chaining because this comparator
  // also runs against partial/mock props in tests; production TableChartProps
  // always has these populated.
  const checks = {
    // These three are plain, serializable per-column config maps. Superset's
    // core datasource pipeline can rebuild them with a new object reference
    // on renders that don't actually change any formatting, so compare by
    // value here - otherwise an incidental new reference looks like a real
    // change and forces a full AG Grid column/row rebuild downstream.
    columnFormats: isEqual(
      a.datasource?.columnFormats,
      b.datasource?.columnFormats,
    ),
    currencyFormats: isEqual(
      a.datasource?.currencyFormats,
      b.datasource?.currencyFormats,
    ),
    verboseMap: isEqual(a.datasource?.verboseMap, b.datasource?.verboseMap),
    currencyCodeColumn:
      a.datasource?.currencyCodeColumn === b.datasource?.currencyCodeColumn,
    knownColumnNames: isEqualArray(
      (a.datasource?.columns ?? []).map(col => col.column_name),
      (b.datasource?.columns ?? []).map(col => col.column_name),
    ),
    knownColumnFilterable: isEqualArray(
      (a.datasource?.columns ?? []).map(col => col.filterable),
      (b.datasource?.columns ?? []).map(col => col.filterable),
    ),
    knownMetricNames: isEqualArray(
      (a.datasource?.metrics ?? []).map(metric => metric.metric_name),
      (b.datasource?.metrics ?? []).map(metric => metric.metric_name),
    ),
    detectedCurrency:
      a.queriesData?.[0]?.detected_currency ===
      b.queriesData?.[0]?.detected_currency,
    tableTimestampFormat:
      a.formData?.tableTimestampFormat === b.formData?.tableTimestampFormat,
    timeGrainSqla: a.formData?.timeGrainSqla === b.formData?.timeGrainSqla,
    columnConfig:
      stringifyWithBigInt(a.formData?.columnConfig || null) ===
      stringifyWithBigInt(b.formData?.columnConfig || null),
    metrics: isEqualArray(a.formData?.metrics, b.formData?.metrics),
    colnames: isEqualArray(
      a.queriesData?.[0]?.colnames,
      b.queriesData?.[0]?.colnames,
    ),
    coltypes: isEqualArray(
      a.queriesData?.[0]?.coltypes,
      b.queriesData?.[0]?.coltypes,
    ),
    extraFilters:
      stringifyWithBigInt(a.formData?.extraFilters || null) ===
      stringifyWithBigInt(b.formData?.extraFilters || null),
    extraFormData:
      stringifyWithBigInt(a.formData?.extraFormData || null) ===
      stringifyWithBigInt(b.formData?.extraFormData || null),
    rawColumnConfig:
      stringifyWithBigInt(a.rawFormData?.column_config || null) ===
      stringifyWithBigInt(b.rawFormData?.column_config || null),
    // Decides which dataset column a renamed adhoc column takes its
    // filterable flag from.
    columnLabelToNameMap: isEqual(
      getColumnLabelToNameMap(a.rawFormData),
      getColumnLabelToNameMap(b.rawFormData),
    ),
    descriptions: stringifyWithBigInt(descA) === stringifyWithBigInt(descB),
  };
  return Object.values(checks).every(Boolean);
}
