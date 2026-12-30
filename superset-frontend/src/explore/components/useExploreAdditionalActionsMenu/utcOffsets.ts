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
  type ChartDataResponseResult,
  DateWithFormatter,
  formatUtcOffset,
  getTimeZoneOffset,
  getWallTimeOffsets,
  type QueryData,
} from '@superset-ui/core';

const asText = (wall: number): string => {
  const [text, fraction] = new Date(wall)
    .toISOString()
    .replace('T', ' ')
    .replace('Z', '')
    .split('.');
  return fraction === '000' ? text : `${text}.${fraction}000`;
};

/** An instant as text on the clock of `timezone`: `2026-12-04 14:31:00-05:00`. */
export const instantWithOffset = (
  instant: number,
  timezone: string,
): string => {
  let offset = 0;
  try {
    offset = getTimeZoneOffset(instant, timezone);
  } catch {
    // The browser does not know the time zone. The time in UTC is correct too.
  }
  return `${asText(instant + offset)}${formatUtcOffset(offset)}`;
};

/**
 * A wall clock time, which the server sends as if it were UTC, as text with its UTC
 * offset, in the format of the server's exports: `2026-12-04 14:31:00-05:00`.
 *
 * A time in the hour that clocks repeat gets no offset, because it could be either.
 * A bucket longer than an hour starts at the first of the two.
 */
export const localTimeWithOffset = (
  wall: number,
  timezone: string,
  isLongBucket = false,
): string => {
  const time = asText(wall);
  try {
    const offsets = getWallTimeOffsets(wall, timezone);
    return offsets.length > 1 && !isLongBucket
      ? time
      : `${time}${formatUtcOffset(offsets[0])}`;
  } catch {
    // The browser does not know the time zone, or the date is out of its range.
    return time;
  }
};

/** The rows of the current view, with the times of the dataset as text. */
export const withUtcOffsets = <T extends Record<string, unknown>>(
  rows: T[],
  result?: Pick<
    ChartDataResponseResult,
    'column_timezones' | 'long_bucket_columns'
  >,
): T[] => {
  const zones = Object.entries(result?.column_timezones ?? {});
  if (!zones.length) return rows;
  return rows.map(row => {
    const times = zones.flatMap(([column, timezone]) => {
      const value = row[column];
      // An empty cell of a table is a date object around `null`.
      const isEmpty = value instanceof DateWithFormatter && value.input == null;
      const wall = value instanceof Date ? value.getTime() : value;
      return !isEmpty && typeof wall === 'number' && Number.isFinite(wall)
        ? [
            [
              column,
              localTimeWithOffset(
                wall,
                timezone,
                result?.long_bucket_columns?.includes(column),
              ),
            ],
          ]
        : [];
    });
    return { ...row, ...Object.fromEntries(times) };
  });
};

/** The rows of a chart, with the times of a repeated hour told apart as text. */
export const withInstantsAsText = (result: QueryData): QueryData['data'] => {
  const { column_timezones: timezones, instant_columns: columns } =
    result as Partial<ChartDataResponseResult>;
  if (!columns?.length || !Array.isArray(result.data)) return result.data;
  return result.data.map((row: Record<string, unknown>) => ({
    ...row,
    ...Object.fromEntries(
      columns.flatMap(column => {
        const value = row[column];
        const timezone = timezones?.[column];
        return timezone && typeof value === 'number' && Number.isFinite(value)
          ? [[column, instantWithOffset(value, timezone)]]
          : [];
      }),
    ),
  }));
};
