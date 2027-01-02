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

import { t } from '@apache-superset/core/translation';
import {
  type ChartDataResponseResult,
  type DataRecord,
  formatUtcOffset,
  getTimeZoneOffset,
  getWallTimeOffsets,
} from '@superset-ui/core';

type TimeAxisQuery = Pick<
  ChartDataResponseResult,
  'column_timezones' | 'instant_columns'
> & { data?: DataRecord[] };

type Formatter = (value: number | string) => string;

/**
 * A time axis on which an hour repeats, because clocks go back.
 *
 * Two hours with the same name need two places. So the axis runs on the UTC offset
 * of its first time, and each value on it converts to the clock of the dataset.
 */
export interface RepeatedHourAxis {
  /** The time zone of the axis: UTC if the browser does not know that of the dataset. */
  timezone: string;
  /** The rows of each query, with their x values as places on the axis. */
  data: DataRecord[][];
  /** The wall clock time at a place on the axis, as if it were UTC. */
  toWallTime: <T>(value: T) => T;
  /** Formats the wall clock time, with the UTC offset in a repeated hour. */
  withOffset: <F>(formatter: F) => F;
  /**
   * The time zone for the title of the axis, and the start of the time that the chart
   * shows twice.
   * The labels of that time can be hidden when bars are narrow, and an image has no
   * tooltips.
   */
  zoneTitle: string;
}

function isKnownTimeZone(timezone: string): boolean {
  try {
    getTimeZoneOffset(0, timezone);
    return true;
  } catch {
    return false;
  }
}

const QUARTER_HOUR = 15 * 60 * 1000;

/** When the repeated time around `wall` starts. Not on the hour in every zone. */
function getRepeatStart(wall: number, timezone: string): number {
  const repeats = (time: number) =>
    getWallTimeOffsets(time, timezone).length > 1;
  let start = wall - (wall % QUARTER_HOUR);
  while (repeats(start - QUARTER_HOUR)) start -= QUARTER_HOUR;
  return start;
}

function getZoneTitle(instants: unknown[], timezone: string): string {
  const offsets = new Set<number>();
  let firstRepeated = Infinity;
  instants.forEach(instant => {
    if (typeof instant !== 'number') return;
    const offset = getTimeZoneOffset(instant, timezone);
    const wall = instant + offset;
    if (getWallTimeOffsets(wall, timezone).length < 2) return;
    offsets.add(offset);
    firstRepeated = Math.min(firstRepeated, wall);
  });
  if (offsets.size < 2) return timezone;
  // Clocks go back, so the first of the two has the larger offset.
  const [first, second] = [...offsets].sort((a, b) => b - a);
  return t('%(timezone)s, %(hour)s twice: %(first)s, %(second)s', {
    timezone,
    hour: new Date(getRepeatStart(firstRepeated, timezone))
      .toISOString()
      .slice(11, 16),
    first: formatUtcOffset(first),
    second: formatUtcOffset(second),
  });
}

/** The axis of `column`, or `undefined` if no hour repeats on it. */
export function getRepeatedHourAxis(
  queries: TimeAxisQuery[],
  column: string,
): RepeatedHourAxis | undefined {
  const holdsInstants = (query: TimeAxisQuery) =>
    !!query.instant_columns?.includes(column);
  const zone = queries.find(holdsInstants)?.column_timezones?.[column];
  if (!zone) return undefined;
  const timezone = isKnownTimeZone(zone) ? zone : 'UTC';

  const instants = queries.map(query =>
    (query.data ?? []).map(row => {
      const value = row[column];
      if (typeof value !== 'number' || holdsInstants(query)) return value;
      return value - getWallTimeOffsets(value, timezone)[0];
    }),
  );
  const first = instants
    .flat()
    .reduce<number>(
      (min, value) => (typeof value === 'number' ? Math.min(min, value) : min),
      Infinity,
    );
  const base = Number.isFinite(first) ? getTimeZoneOffset(first, timezone) : 0;

  const offsetAt = (place: number) => getTimeZoneOffset(place - base, timezone);
  // A category axis has its values as text.
  const toPlace = (value: unknown) =>
    typeof value === 'string' && value.trim() ? Number(value) : value;
  const isPlace = (value: unknown): value is number =>
    typeof value === 'number' && Number.isFinite(value);

  return {
    timezone,
    zoneTitle: getZoneTitle(instants.flat(), timezone),
    data: queries.map((query, index) =>
      (query.data ?? []).map((row, rowIndex) => {
        const instant = instants[index][rowIndex];
        return typeof instant === 'number'
          ? { ...row, [column]: instant + base }
          : row;
      }),
    ),
    toWallTime: <T>(value: T): T => {
      const place = toPlace(value);
      if (!isPlace(place)) return value;
      const wall = place - base + offsetAt(place);
      return (typeof value === 'string' ? String(wall) : wall) as T;
    },
    withOffset: <F>(formatter: F): F => {
      const format = formatter as Formatter;
      const wrapper: Formatter = value => {
        const place = toPlace(value);
        if (!isPlace(place)) return format(value);
        const offset = offsetAt(place);
        const wall = place - base + offset;
        const text = format(wall);
        return getWallTimeOffsets(wall, timezone).length > 1
          ? `${text} ${formatUtcOffset(offset)}`
          : text;
      };
      // ECharts caches the labels that it renders by the ID of their formatter.
      return Object.assign(wrapper, {
        id: `${(format as { id?: string }).id}|${timezone}|${base}`,
      }) as F;
    },
  };
}
