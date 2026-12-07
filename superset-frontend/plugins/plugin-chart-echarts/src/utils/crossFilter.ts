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
import { GenericDataType } from '@apache-superset/core/common';
import {
  DataRecordValue,
  getColumnLabel,
  getTimeFormatter,
  QueryFormColumn,
  QueryObjectFilterClause,
} from '@superset-ui/core';
import { EMPTY_STRING } from '../constants';
import { formatSeriesName } from './series';

/**
 * Selection-key part. `bigint` is wrapped so it does not share a key with the
 * decimal string of the same digits (`42n` vs `'42'`). `JSON.stringify` cannot
 * encode a bare `bigint`.
 */
export function toKeyPart(
  value: DataRecordValue | undefined,
): string | number | boolean | null | { bigint: string } {
  if (value == null) {
    return null;
  }
  if (typeof value === 'bigint') {
    return { bigint: value.toString() };
  }
  return value instanceof Date ? value.toISOString() : value;
}

/**
 * `bigint` throws in `JSON.stringify`, and the data mask is serialized into
 * dashboard state and the chart-data request.
 */
export function toJsonSafeFilterValue(
  value: Exclude<DataRecordValue, null>,
): Exclude<DataRecordValue, null | bigint> {
  return typeof value === 'bigint' ? value.toString() : value;
}

/**
 * Keys stored in `filterState.selectedValues`. Dashboard state keeps them as
 * an array or as an object with numeric keys.
 */
export function getSelectedCrossFilterKeys(selectedValues: unknown): string[] {
  if (!selectedValues) {
    return [];
  }
  if (Array.isArray(selectedValues)) {
    return selectedValues.map(value => String(value));
  }
  if (typeof selectedValues === 'object') {
    return Object.values(selectedValues as Record<string, unknown>).map(value =>
      String(value),
    );
  }
  return [];
}

/** One dimension of a cross-filter: `IS NULL` or a single-value `IN`. */
export function dimensionFilter(
  col: QueryFormColumn,
  value: DataRecordValue,
): QueryObjectFilterClause {
  if (value == null) {
    return { col, op: 'IS NULL' };
  }
  return { col, op: 'IN', val: [toJsonSafeFilterValue(value)] };
}

/**
 * Chip text for one dimension. An empty string is labeled before
 * `formatSeriesName`, which would leave it blank. Temporal values use the
 * axis time format. Numbers stay unformatted: the smart number formatter
 * would abbreviate an id or a year.
 */
export function formatCrossFilterDimensionValue(
  col: QueryFormColumn,
  value: DataRecordValue,
  {
    coltypeMapping,
    timeFormat,
  }: {
    coltypeMapping?: Record<string, number> | Record<string, GenericDataType>;
    timeFormat?: string;
  } = {},
): string {
  if (value === '') {
    return EMPTY_STRING;
  }
  return formatSeriesName(value, {
    timeFormatter: getTimeFormatter(timeFormat),
    coltype: coltypeMapping?.[getColumnLabel(col)] as
      | GenericDataType
      | undefined,
  });
}
