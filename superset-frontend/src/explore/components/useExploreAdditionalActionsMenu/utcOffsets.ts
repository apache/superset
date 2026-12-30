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
} from '@superset-ui/core';

const DAY = 24 * 60 * 60 * 1000;

/** The UTC offset of `timezone` at an instant, in milliseconds. */
const offsetAt = (instant: number, timezone: string): number => {
  const parts: Record<string, number> = {};
  new Intl.DateTimeFormat('en-US', {
    timeZone: timezone,
    hourCycle: 'h23',
    year: 'numeric',
    month: 'numeric',
    day: 'numeric',
    hour: 'numeric',
    minute: 'numeric',
    second: 'numeric',
  })
    .formatToParts(instant)
    .forEach(({ type, value }) => {
      parts[type] = Number(value);
    });
  const { year, month, day, hour, minute, second } = parts;
  return (
    Date.UTC(year, month - 1, day, hour, minute, second) -
    Math.floor(instant / 1000) * 1000
  );
};

const formatOffset = (offset: number): string => {
  const minutes = Math.round(Math.abs(offset) / 60000);
  const pad = (value: number) => String(value).padStart(2, '0');
  return `${offset < 0 ? '-' : '+'}${pad(Math.floor(minutes / 60))}:${pad(minutes % 60)}`;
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
  const [text, fraction] = new Date(wall)
    .toISOString()
    .replace('T', ' ')
    .replace('Z', '')
    .split('.');
  const time = fraction === '000' ? text : `${text}.${fraction}000`;
  try {
    const [before, after] = [wall - DAY, wall + DAY].map(value =>
      offsetAt(value, timezone),
    );
    const [first, second] = [before, after].map(
      offset => offsetAt(wall - offset, timezone) === offset,
    );
    if (first && second && before !== after && !isLongBucket) return time;
    return `${time}${formatOffset(second && !first ? after : before)}`;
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
