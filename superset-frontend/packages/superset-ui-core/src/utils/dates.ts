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

import dayjs, { Dayjs, ConfigType } from 'dayjs';
import utc from 'dayjs/plugin/utc';
import timezone from 'dayjs/plugin/timezone';
import calendar from 'dayjs/plugin/calendar';
import relativeTime from 'dayjs/plugin/relativeTime';
import customParseFormat from 'dayjs/plugin/customParseFormat';
import duration from 'dayjs/plugin/duration';
import updateLocale from 'dayjs/plugin/updateLocale';
import localizedFormat from 'dayjs/plugin/localizedFormat';

dayjs.extend(utc);
dayjs.extend(timezone);
dayjs.extend(calendar);
dayjs.extend(relativeTime);
dayjs.extend(customParseFormat);
dayjs.extend(duration);
dayjs.extend(updateLocale);
dayjs.extend(localizedFormat);

dayjs.updateLocale('en', {
  invalidDate: 'Invalid date',
});

// Extended Dayjs instance type with plugin methods.
// When extending dayjs with a new plugin, add its instance methods here.
export interface ExtendedDayjs extends Dayjs {
  // Derived from dayjs/plugin/utc
  utc(keepLocalTime?: boolean): ExtendedDayjs;
  local(): ExtendedDayjs;
  isUTC(): boolean;
  // Derived from dayjs/plugin/timezone
  tz(timezone?: string, keepLocalTime?: boolean): ExtendedDayjs;
  // Derived from dayjs/plugin/relativeTime
  fromNow(withoutSuffix?: boolean): string;
  toNow(withoutSuffix?: boolean): string;
  from(compared: ConfigType, withoutSuffix?: boolean): string;
  to(compared: ConfigType, withoutSuffix?: boolean): string;
  // Derived from dayjs/plugin/calendar
  calendar(referenceTime?: ConfigType, formats?: object): string;
}

// Type for dayjs factory with all plugins loaded.
// When extending dayjs with a new plugin, add its static methods here.
type DayjsWithPlugins = {
  (config?: ConfigType, format?: string, strict?: boolean): ExtendedDayjs;
  // Derived from dayjs/plugin/utc
  utc(config?: ConfigType, format?: string, strict?: boolean): ExtendedDayjs;
  // Derived from dayjs/plugin/timezone
  tz: {
    (input?: ConfigType, timezone?: string): ExtendedDayjs;
    guess(): string;
    setDefault(timezone?: string): void;
  };
  // Derived from dayjs/plugin/updateLocale
  updateLocale(locale: string, config: object): object;
} & Omit<typeof dayjs, 'utc' | 'tz'>;

export const extendedDayjs = dayjs as unknown as DayjsWithPlugins;
export type { Dayjs, ConfigType };

const MS_PER_HOUR = 60 * 60 * 1000;

export const fDuration = function (
  t1: number,
  t2: number,
  format = 'HH:mm:ss.SSS',
): string {
  const diffMs = t2 - t1;
  if (!Number.isFinite(diffMs)) {
    return dayjs(new Date(diffMs)).utc().format(format);
  }
  const absMs = Math.abs(diffMs);
  const duration = dayjs(new Date(absMs));
  const totalHours = Math.floor(absMs / MS_PER_HOUR);
  const resolvedFormat = format.replace(
    /(\[[^\]]*\])|HH|H/g,
    (match, escaped) => {
      if (escaped) {
        return escaped;
      }
      const formattedHours =
        match === 'HH'
          ? String(totalHours).padStart(2, '0')
          : String(totalHours);
      return `[${formattedHours}]`;
    },
  );
  const sign = diffMs < 0 ? '-' : '';
  return `${sign}${duration.utc().format(resolvedFormat)}`;
};

export const now = function (): number {
  // seconds from EPOCH as a float
  return dayjs().utc().valueOf();
};

export const epochTimeXHoursAgo = function (h: number): number {
  return dayjs().subtract(h, 'hours').utc().valueOf();
};

export const epochTimeXDaysAgo = function (d: number): number {
  return dayjs().subtract(d, 'days').utc().valueOf();
};

export const epochTimeXYearsAgo = function (y: number): number {
  return dayjs().subtract(y, 'years').utc().valueOf();
};

export const isDST = function (date: Dayjs, timezoneName: string): boolean {
  const dateInZone = date.tz(timezoneName);
  const year = dateInZone.year();
  // Standard time is the smaller of the January/July offsets. January is
  // not always standard time: southern-hemisphere zones are on daylight
  // saving time then, so a fixed January reference inverts the result.
  const standardOffset = Math.min(
    dayjs.tz(`${year}-01-01`, timezoneName).utcOffset(),
    dayjs.tz(`${year}-07-01`, timezoneName).utcOffset(),
  );
  return dateInZone.utcOffset() > standardOffset;
};
