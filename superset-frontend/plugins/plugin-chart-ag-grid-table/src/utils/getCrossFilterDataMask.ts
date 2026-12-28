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
  DataRecordFilters,
  DataRecordValue,
  DateWithFormatter,
  DTTM_ALIAS,
  ensureIsArray,
  TimeGranularity,
} from '@superset-ui/core';

/**
 * The value a cross-filter sends for a cell value. Dates go out as epoch
 * milliseconds. A temporal column whose values come back as epoch strings
 * (e.g. "1585932584140") sends them as numbers, so the receiving chart
 * compares against a timestamp rather than a string it can't parse.
 */
export const getCrossFilterValue = (
  value: DataRecordValue,
  isTemporal?: boolean,
): DataRecordValue => {
  const input = value instanceof DateWithFormatter ? value.input : value;
  if (
    isTemporal &&
    typeof input === 'string' &&
    input.trim() !== '' &&
    Number.isFinite(Number(input))
  ) {
    return Number(input);
  }
  if (value instanceof Date) {
    return value.getTime();
  }
  return value;
};

type GetCrossFilterDataMaskProps = {
  key: string;
  value: DataRecordValue;
  filters?: DataRecordFilters;
  timeGrain?: TimeGranularity;
  grainColumns?: ReadonlySet<string>;
  isActiveFilterValue: (key: string, val: DataRecordValue) => boolean;
  timestampFormatter: (value: DataRecordValue) => string;
  columnLabelToNameMap?: Record<string, string>;
  isTemporalColumn?: (key: string) => boolean;
};

type BuildSelectionCrossFilterProps = {
  key: string;
  values: DataRecordValue[];
  timeGrain?: TimeGranularity;
  grainColumns?: ReadonlySet<string>;
  timestampFormatter: (value: DataRecordValue) => string;
  columnLabelToNameMap?: Record<string, string>;
  isTemporalColumn?: (key: string) => boolean;
};

// Query results are keyed by a column's label. For an adhoc (custom SQL)
// column with a custom label, the receiving chart needs the expression
// instead, so the emitted filter names that. The filter state keeps the
// label, which is what the table matches against to highlight cells.
const resolveFilterColumn = (
  key: string,
  columnLabelToNameMap?: Record<string, string>,
) => columnLabelToNameMap?.[key] ?? key;

export const buildSelectionCrossFilterDataMask = ({
  key,
  values,
  timeGrain,
  grainColumns,
  timestampFormatter,
  columnLabelToNameMap,
  isTemporalColumn,
}: BuildSelectionCrossFilterProps) => {
  if (values.length === 0) {
    return {
      dataMask: {
        extraFormData: { filters: [] },
        filterState: { label: null, value: null, filters: null },
      },
    };
  }

  const updatedFilters: DataRecordFilters = { [key]: values };
  const isTimestamp = key === DTTM_ALIAS;
  const label = values
    .map(v => (isTimestamp ? timestampFormatter(v) : v))
    .join(', ');

  return {
    dataMask: {
      extraFormData: {
        filters: [
          {
            col: resolveFilterColumn(key, columnLabelToNameMap),
            op: 'IN' as const,
            val: values.map(el =>
              getCrossFilterValue(el, isTemporalColumn?.(key))!,
            ),
            ...(grainColumns?.has(key) && timeGrain
              ? { grain: timeGrain }
              : {}),
          },
        ],
      },
      filterState: {
        label,
        value: [values],
        filters: updatedFilters,
      },
    },
  };
};

export const getCrossFilterDataMask = ({
  key,
  value,
  filters,
  timeGrain,
  grainColumns,
  isActiveFilterValue,
  timestampFormatter,
  columnLabelToNameMap,
  isTemporalColumn,
}: GetCrossFilterDataMaskProps) => {
  let updatedFilters = { ...filters };
  if (filters && isActiveFilterValue(key, value)) {
    updatedFilters = {};
  } else {
    updatedFilters = {
      [key]: [value],
    };
  }
  if (Array.isArray(updatedFilters[key]) && updatedFilters[key].length === 0) {
    delete updatedFilters[key];
  }

  const groupBy = Object.keys(updatedFilters);
  const groupByValues = Object.values(updatedFilters);
  const labelElements: string[] = [];
  groupBy.forEach(col => {
    const isTimestamp = col === DTTM_ALIAS;
    const filterValues = ensureIsArray(updatedFilters?.[col]);
    if (filterValues.length) {
      const valueLabels = filterValues.map(value =>
        isTimestamp ? timestampFormatter(value) : value,
      );
      labelElements.push(`${valueLabels.join(', ')}`);
    }
  });

  return {
    dataMask: {
      extraFormData: {
        filters:
          groupBy.length === 0
            ? []
            : groupBy.map(col => {
                const val = ensureIsArray(updatedFilters?.[col]);
                const filterCol = resolveFilterColumn(
                  col,
                  columnLabelToNameMap,
                );
                if (!val.length)
                  return {
                    col: filterCol,
                    op: 'IS NULL' as const,
                  };
                return {
                  col: filterCol,
                  op: 'IN' as const,
                  val: val.map(el =>
                    getCrossFilterValue(el, isTemporalColumn?.(col))!,
                  ),
                  ...(grainColumns?.has(col) && timeGrain
                    ? { grain: timeGrain }
                    : {}),
                };
              }),
      },
      filterState: {
        label: labelElements.join(', '),
        value: groupByValues.length ? groupByValues : null,
        filters:
          updatedFilters && Object.keys(updatedFilters).length
            ? updatedFilters
            : null,
      },
    },
    isCurrentValueSelected: isActiveFilterValue(key, value),
  };
};
