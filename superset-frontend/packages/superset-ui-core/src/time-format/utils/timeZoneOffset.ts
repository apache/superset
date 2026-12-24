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

const DAY = 24 * 60 * 60 * 1000;

const formatters = new Map<string, Intl.DateTimeFormat>();

const getFormatter = (timezone: string): Intl.DateTimeFormat => {
  let formatter = formatters.get(timezone);
  if (!formatter) {
    formatter = new Intl.DateTimeFormat('en-US', {
      timeZone: timezone,
      hourCycle: 'h23',
      year: 'numeric',
      month: 'numeric',
      day: 'numeric',
      hour: 'numeric',
      minute: 'numeric',
      second: 'numeric',
    });
    formatters.set(timezone, formatter);
  }
  return formatter;
};

/** The UTC offset of `timezone` at an instant, in milliseconds. */
export const getTimeZoneOffset = (
  instant: number,
  timezone: string,
): number => {
  const parts: Record<string, number> = {};
  getFormatter(timezone)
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

/**
 * The UTC offsets of a wall clock time, given as if it were UTC, in milliseconds.
 *
 * There are two, the earlier instant first, in an hour that clocks repeat. A time
 * that clocks skip gets the offset from before the change.
 */
export const getWallTimeOffsets = (
  wall: number,
  timezone: string,
): number[] => {
  const candidates = [wall - DAY, wall + DAY].map(value =>
    getTimeZoneOffset(value, timezone),
  );
  const offsets = [...new Set(candidates)].filter(
    offset => getTimeZoneOffset(wall - offset, timezone) === offset,
  );
  return offsets.length ? offsets : candidates.slice(0, 1);
};

/** A UTC offset in milliseconds as text: `-05:00`. */
export const formatUtcOffset = (offset: number): string => {
  const minutes = Math.round(Math.abs(offset) / 60000);
  const pad = (value: number) => String(value).padStart(2, '0');
  return `${offset < 0 ? '-' : '+'}${pad(Math.floor(minutes / 60))}:${pad(minutes % 60)}`;
};
