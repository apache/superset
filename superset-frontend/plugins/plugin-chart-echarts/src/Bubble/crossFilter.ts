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
  DataRecordValue,
  QueryFormColumn,
  QueryObjectFilterClause,
} from '@superset-ui/core';
import { EMPTY_STRING, NULL_STRING } from '../constants';
import {
  dimensionFilter,
  formatCrossFilterDimensionValue,
  toKeyPart,
} from '../utils/crossFilter';

/** Scatter point payload: [x, y, size, entity, series]. */
export type BubbleDatum = [
  DataRecordValue,
  DataRecordValue,
  DataRecordValue,
  DataRecordValue,
  DataRecordValue,
];

export const ENTITY_INDEX = 3;
export const SERIES_INDEX = 4;

/**
 * Human-readable text for a dimension value, used for series names and
 * tooltips. `null` and `''` stay distinguishable because they produce
 * different filters (`IS NULL` vs `IN ['']`).
 */
export function formatBubbleValue(value: DataRecordValue): string {
  if (value == null) {
    return NULL_STRING;
  }
  const text = String(value);
  return text === '' ? EMPTY_STRING : text;
}

export function isBubbleDatum(value: unknown): value is BubbleDatum {
  return Array.isArray(value) && value.length > SERIES_INDEX;
}

/**
 * Stable identifier of a bubble, stored in `filterState.selectedValues`.
 * A JSON array keeps entity and series unambiguous (including `null` vs `''`
 * and `1` vs `'1'`) and survives serialization into dashboard state.
 */
export function getBubbleCrossFilterKey(
  entityValue: DataRecordValue,
  seriesValue: DataRecordValue | undefined,
  hasSeries: boolean,
): string {
  const parts = hasSeries
    ? [toKeyPart(entityValue), toKeyPart(seriesValue)]
    : [toKeyPart(entityValue)];
  return JSON.stringify(parts);
}

type CrossFilterLabelFormat = {
  coltypeMapping?: Record<string, number>;
  timeFormat?: string;
};

export function getBubbleCrossFilterLabel(
  entity: QueryFormColumn,
  entityValue: DataRecordValue,
  series: QueryFormColumn | undefined,
  seriesValue: DataRecordValue | undefined,
  format: CrossFilterLabelFormat,
): string {
  const entityPart = formatCrossFilterDimensionValue(
    entity,
    entityValue,
    format,
  );
  if (!series) {
    return entityPart;
  }
  return `${entityPart}, ${formatCrossFilterDimensionValue(series, seriesValue ?? null, format)}`;
}

export function getBubbleCrossFilterDataMask({
  entity,
  series,
  datum,
  selectedKeys,
  coltypeMapping,
  dateFormat,
}: {
  entity: QueryFormColumn;
  series?: QueryFormColumn;
  datum: BubbleDatum;
  selectedKeys: string[];
  coltypeMapping?: Record<string, number>;
  dateFormat?: string;
}) {
  const hasSeries = Boolean(series);
  const entityValue = datum[ENTITY_INDEX];
  const seriesValue = datum[SERIES_INDEX];
  const key = getBubbleCrossFilterKey(entityValue, seriesValue, hasSeries);
  const isCurrentValueSelected = selectedKeys.includes(key);
  const nextKeys = isCurrentValueSelected ? [] : [key];
  const label = getBubbleCrossFilterLabel(
    entity,
    entityValue,
    hasSeries ? series : undefined,
    seriesValue,
    {
      coltypeMapping,
      timeFormat: dateFormat,
    },
  );
  const filters: QueryObjectFilterClause[] =
    nextKeys.length === 0
      ? []
      : [
          dimensionFilter(entity, entityValue),
          ...(hasSeries && series
            ? [dimensionFilter(series, seriesValue)]
            : []),
        ];

  return {
    dataMask: {
      extraFormData: {
        filters,
      },
      filterState: {
        // `label` is the chip text. `selectedValues` keeps the join key so a
        // second click can clear the same bubble.
        label: nextKeys.length ? label : null,
        value: nextKeys.length ? label : null,
        selectedValues: nextKeys.length ? nextKeys : null,
      },
    },
    isCurrentValueSelected,
  };
}
