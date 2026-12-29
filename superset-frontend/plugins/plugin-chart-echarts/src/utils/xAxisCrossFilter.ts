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
  createTimeRangeFromGranularity,
  type QueryFormColumn,
  type TimeGranularity,
} from '@superset-ui/core';
import { logging } from '@apache-superset/core/utils';
import { X_AXIS_CROSS_FILTER_SOURCE } from '../constants';

export const getTimestampFromTimeAxisValue = (value: string | number) => {
  if (typeof value === 'number') {
    return Number.isFinite(value) ? value : undefined;
  }
  const timestamp = Date.parse(value);
  if (Number.isNaN(timestamp)) {
    logging.warn('Unable to parse time axis value for cross-filtering', value);
  }
  return Number.isNaN(timestamp) ? undefined : timestamp;
};

// Day, month, and year ranges end at 23:59:59.999, so adding 1ms lands on a
// whole-second next bucket boundary. The formatter intentionally emits seconds.
const formatDateTime = (date: Date) =>
  `${[
    date.getUTCFullYear(),
    String(date.getUTCMonth() + 1).padStart(2, '0'),
    String(date.getUTCDate()).padStart(2, '0'),
  ].join('-')}T${[
    String(date.getUTCHours()).padStart(2, '0'),
    String(date.getUTCMinutes()).padStart(2, '0'),
    String(date.getUTCSeconds()).padStart(2, '0'),
  ].join(':')}`;

const getFilterState = (values: string[]) => ({
  label: values.length ? values : undefined,
  value: values.length ? values : null,
  selectedValues: values.length ? values : null,
  ...(values.length && {
    crossFilterSource: X_AXIS_CROSS_FILTER_SOURCE,
  }),
});

/** Cross-filter by a value of a categorical x-axis. */
export const getXAxisCrossFilter = (
  xAxisValue: string | number,
  col: QueryFormColumn,
  selected: string[],
) => {
  const stringValue = String(xAxisValue);
  const isCurrentValueSelected = selected.includes(stringValue);
  const values = isCurrentValueSelected
    ? selected.filter(v => v !== stringValue)
    : [stringValue];

  return {
    dataMask: {
      extraFormData: {
        filters: values.length ? [{ col, op: 'IN' as const, val: values }] : [],
      },
      filterState: getFilterState(values),
    },
    isCurrentValueSelected,
  };
};

/** Cross-filter by the time bucket of a temporal x-axis. */
export const getTimeAxisCrossFilter = (
  clickedTimestamp: number,
  col: QueryFormColumn | undefined,
  grain: TimeGranularity | undefined,
  selected: string[],
) => {
  if (!col || !grain) {
    return {
      dataMask: {
        extraFormData: { filters: [] },
        filterState: getFilterState([]),
      },
      isCurrentValueSelected: false,
    };
  }

  const [start, inclusiveEnd] = createTimeRangeFromGranularity(
    new Date(clickedTimestamp),
    grain,
    false,
  );
  const exclusiveEnd = new Date(inclusiveEnd.getTime() + 1);
  const timeRange = `${formatDateTime(start)} : ${formatDateTime(exclusiveEnd)}`;
  const isCurrentValueSelected = selected.includes(timeRange);
  const values = isCurrentValueSelected ? [] : [timeRange];

  return {
    dataMask: {
      extraFormData: {
        filters: values.length
          ? [{ col, op: 'TEMPORAL_RANGE' as const, val: timeRange }]
          : [],
        // The backend writes the query's time_range into the TEMPORAL_RANGE
        // filters on the cross-filtered column and on the target chart's
        // time columns, so without this override target charts would keep
        // their own saved ranges there and ignore the clicked bucket.
        ...(values.length ? { time_range: timeRange } : {}),
      },
      filterState: getFilterState(values),
    },
    isCurrentValueSelected,
  };
};
