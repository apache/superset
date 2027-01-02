/*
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
  TimeGranularity,
  LOCAL_PREFIX,
  PREVIEW_TIME,
  getTimeFormatter,
  formatTime,
  getTimeFormatterForGranularity,
  formatTimeRange,
  getTimeFormatterRegistry,
} from '@superset-ui/core';
import TimeFormatterRegistry from '../../src/time-format/TimeFormatterRegistry';
import TimeFormatsForGranularity from '../../src/time-format/TimeFormatsForGranularity';

test('TimeFormatterRegistrySingleton getTimeFormatterRegistry() returns a TimeFormatterRegistry', () => {
  expect(getTimeFormatterRegistry()).toBeInstanceOf(TimeFormatterRegistry);
});

test('TimeFormatterRegistrySingleton getTimeFormatter(format) returns a format function', () => {
  const format = getTimeFormatter('%d/%m/%Y');
  expect(format(PREVIEW_TIME)).toEqual('14/02/2017');
});
test('TimeFormatterRegistrySingleton getTimeFormatter(format) falls back to default format if format is not specified', () => {
  const format = getTimeFormatter();
  expect(format(PREVIEW_TIME)).toEqual('2017-02-14 11:22:33');
});
test(`TimeFormatterRegistrySingleton getTimeFormatter(format) use local time when format string has LOCAL_PREFIX (${LOCAL_PREFIX})`, () => {
  const format = getTimeFormatter('local!%m-%d %H:%M');
  expect(format(new Date(2019, 5, 18, 11, 23))).toEqual('06-18 11:23');
});

test('TimeFormatterRegistrySingleton getTimeFormatterForGranularity(granularity?) returns the default formatter for that granularity', () => {
  const date = new Date(Date.UTC(2020, 4, 10)); // May 10, 2020 is Sunday
  expect(getTimeFormatterForGranularity(TimeGranularity.DATE)(date)).toEqual(
    '2020-05-10',
  );
});

test('TimeFormatterRegistrySingleton formatTimeRange(format?, values) format the given time range with specified format', () => {
  expect(
    formatTimeRange('%m-%d', [
      new Date(Date.UTC(2017, 1, 1)),
      new Date(Date.UTC(2017, 1, 2)),
    ]),
  ).toEqual('02-01 — 02-02');
});
test('TimeFormatterRegistrySingleton formatTimeRange(format?, values) show only one value if start and end are equal after formatting', () => {
  expect(
    formatTimeRange('%m-%d', [
      new Date(Date.UTC(2017, 1, 1)),
      new Date(Date.UTC(2017, 1, 1, 10)),
    ]),
  ).toEqual('02-01');
});
test('TimeFormatterRegistrySingleton formatTimeRange(format?, values) falls back to default format if format is not specified', () => {
  expect(
    formatTimeRange(undefined, [
      new Date(Date.UTC(2017, 1, 1)),
      new Date(Date.UTC(2017, 1, 2)),
    ]),
  ).toEqual('2017-02-01 00:00:00 — 2017-02-02 00:00:00');
});

test('TimeFormatterRegistrySingleton formatTime(format?, value, granularity?) without granularity format the given time using the specified format', () => {
  const output = formatTime('%Y-%m-%d', PREVIEW_TIME);
  expect(output).toEqual('2017-02-14');
});
test('TimeFormatterRegistrySingleton formatTime(format?, value, granularity?) without granularity falls back to the default formatter if the format is undefined', () => {
  expect(formatTime(undefined, PREVIEW_TIME)).toEqual('2017-02-14 11:22:33');
});

test('TimeFormatterRegistrySingleton formatTime(format?, value, granularity?) with granularity format the given time using specified format', () => {
  const output = formatTime(
    '%-m/%d',
    new Date(Date.UTC(2017, 4, 10)),
    TimeGranularity.WEEK,
  );
  expect(output).toEqual('5/10 — 5/16');
});
test('TimeFormatterRegistrySingleton formatTime(format?, value, granularity?) with granularity format the given time using default format if format is not specified', () => {
  const date = new Date(Date.UTC(2020, 4, 10)); // May 10, 2020 is Sunday
  expect(formatTime(undefined, date, TimeGranularity.DATE)).toEqual(
    '2020-05-10',
  );
  expect(formatTime(undefined, date, TimeGranularity.SECOND)).toEqual(
    '2020-05-10 00:00:00',
  );
  expect(formatTime(undefined, date, TimeGranularity.MINUTE)).toEqual(
    '2020-05-10 00:00',
  );
  expect(formatTime(undefined, date, TimeGranularity.FIVE_MINUTES)).toEqual(
    '2020-05-10 00:00 — 2020-05-10 00:04',
  );
  expect(formatTime(undefined, date, TimeGranularity.TEN_MINUTES)).toEqual(
    '2020-05-10 00:00 — 2020-05-10 00:09',
  );
  expect(formatTime(undefined, date, TimeGranularity.FIFTEEN_MINUTES)).toEqual(
    '2020-05-10 00:00 — 2020-05-10 00:14',
  );
  expect(formatTime(undefined, date, TimeGranularity.THIRTY_MINUTES)).toEqual(
    '2020-05-10 00:00 — 2020-05-10 00:29',
  );
  expect(formatTime(undefined, date, TimeGranularity.HOUR)).toEqual(
    '2020-05-10 00:00',
  );
  expect(formatTime(undefined, date, TimeGranularity.DAY)).toEqual(
    '2020-05-10',
  );
  expect(formatTime(undefined, date, TimeGranularity.WEEK)).toEqual(
    '2020-05-10 — 2020-05-16',
  );
  expect(
    formatTime(undefined, date, TimeGranularity.WEEK_STARTING_SUNDAY),
  ).toEqual('2020-05-10 — 2020-05-16');
  expect(
    formatTime(
      undefined,
      new Date(Date.UTC(2020, 4, 11)),
      TimeGranularity.WEEK_STARTING_MONDAY,
    ),
  ).toEqual('2020-05-11 — 2020-05-17');
  expect(
    formatTime(
      undefined,
      new Date(Date.UTC(2020, 4, 10)),
      TimeGranularity.WEEK_ENDING_SUNDAY,
    ),
  ).toEqual('2020-05-04 — 2020-05-10');
  expect(
    formatTime(
      undefined,
      new Date(Date.UTC(2020, 4, 9)),
      TimeGranularity.WEEK_ENDING_SATURDAY,
    ),
  ).toEqual('2020-05-03 — 2020-05-09');
  expect(
    formatTime(
      undefined,
      new Date(Date.UTC(2020, 3, 1)),
      TimeGranularity.MONTH,
    ),
  ).toEqual('Apr 2020');
  expect(
    formatTime(
      undefined,
      new Date(Date.UTC(2020, 3, 1)),
      TimeGranularity.QUARTER,
    ),
  ).toEqual('2020 Q2');
  expect(
    formatTime(undefined, new Date(Date.UTC(2020, 0, 1)), TimeGranularity.YEAR),
  ).toEqual('2020');
});

test.each([
  [TimeGranularity.SECOND, 5, '2020-05-10 00:00:05'],
  [TimeGranularity.FIVE_MINUTES, 0, '2020-05-10 00:00 — 2020-05-10 00:04'],
  [TimeGranularity.FIVE_SECONDS, 5, '2020-05-10 00:00:05 — 00:00:09'],
  [TimeGranularity.THIRTY_SECONDS, 30, '2020-05-10 00:00:30 — 00:00:59'],
  [TimeGranularity.HALF_HOUR, 0, '2020-05-10 00:00 — 2020-05-10 00:29'],
  [TimeGranularity.SIX_HOURS, 0, '2020-05-10 00:00 — 2020-05-10 05:59'],
  [TimeGranularity.QUARTER_YEAR, 0, '2020 Q2'],
] as const)(
  'formats the full %s bucket adaptively',
  (grain, seconds, expected) => {
    expect(
      getTimeFormatterForGranularity(grain)(
        new Date(Date.UTC(2020, 4, 10, 0, 0, seconds)),
      ),
    ).toBe(expected);
  },
);

test.each([
  [TimeGranularity.FIVE_SECONDS, '%H:%M:%S', '08:35:05 — 08:35:09'],
  [TimeGranularity.THIRTY_SECONDS, '%H:%M:%S', '08:35:05 — 08:35:34'],
  [TimeGranularity.HALF_HOUR, '%H:%M:%S', '08:35:05 — 09:05:04'],
  [TimeGranularity.SIX_HOURS, '%H:%M:%S', '08:35:05 — 14:35:04'],
  [TimeGranularity.QUARTER_YEAR, '%Y-%m-%d', '2020-05-10 — 2020-06-30'],
] as const)(
  'respects custom UTC and local formats with %s',
  (grain, format, expected) => {
    expect(
      getTimeFormatter(
        format,
        grain,
      )(new Date(Date.UTC(2020, 4, 10, 8, 35, 5))),
    ).toBe(expected);
    expect(
      getTimeFormatter(
        `local!${format}`,
        grain,
      )(new Date(2020, 4, 10, 8, 35, 5)),
    ).toBe(expected);
  },
);

test.each([
  [TimeGranularity.FIVE_SECONDS, 5, '08:35:09'],
  [TimeGranularity.THIRTY_SECONDS, 30, '08:35:59'],
] as const)(
  'compacts adaptive %s labels in UTC and local time',
  (grain, seconds, end) => {
    expect(
      getTimeFormatterForGranularity(grain)(
        new Date(Date.UTC(2026, 11, 7, 8, 35, seconds)),
      ),
    ).toBe(`2026-12-07 08:35:${seconds.toString().padStart(2, '0')} — ${end}`);
    // Grain defaults can use local! just like explicit timestamp formats.
    const localFormat = jest.replaceProperty(
      TimeFormatsForGranularity,
      grain,
      'local!%Y-%m-%d %H:%M:%S',
    );
    try {
      const formatter = getTimeFormatterForGranularity(grain);
      expect(formatter.useLocalTime).toBe(true);
      expect(formatter(new Date(2026, 11, 7, 8, 35, seconds))).toBe(
        `2026-12-07 08:35:${seconds.toString().padStart(2, '0')} — ${end}`,
      );
      // This range crosses UTC midnight, but not local midnight.
      expect(formatter(new Date(2026, 11, 7, 18, 59, 59))).toBe(
        `2026-12-07 18:59:59 — 19:00:${grain === TimeGranularity.FIVE_SECONDS ? '03' : '28'}`,
      );
    } finally {
      localFormat.restore();
    }
  },
);

test.each([
  [TimeGranularity.FIVE_SECONDS, '00:00:03'],
  [TimeGranularity.THIRTY_SECONDS, '00:00:28'],
] as const)(
  'keeps both dates when %s crosses UTC or local midnight',
  (grain, end) => {
    const expected = `2026-12-31 23:59:59 — 2027-01-01 ${end}`;
    expect(
      getTimeFormatterForGranularity(grain)(
        new Date(Date.UTC(2026, 11, 31, 23, 59, 59)),
      ),
    ).toBe(expected);
    const localFormat = jest.replaceProperty(
      TimeFormatsForGranularity,
      grain,
      'local!%Y-%m-%d %H:%M:%S',
    );
    try {
      // Both instants are on the same UTC date; the guard must use local dates.
      expect(
        getTimeFormatterForGranularity(grain)(
          new Date(2026, 11, 31, 23, 59, 59),
        ),
      ).toBe(expected);
    } finally {
      localFormat.restore();
    }
  },
);

test.each([
  [TimeGranularity.FIVE_SECONDS, '08:35:09'],
  [TimeGranularity.THIRTY_SECONDS, '08:35:34'],
] as const)(
  'keeps explicit full datetime formats and distinct stable IDs for %s',
  (grain, end) => {
    const customFormat = '%Y-%m-%d %H:%M:%S';
    const expected = `2026-12-07 08:35:05 — 2026-12-07 ${end}`;
    const explicit = getTimeFormatter(customFormat, grain);
    expect(explicit(new Date(Date.UTC(2026, 11, 7, 8, 35, 5)))).toBe(expected);
    expect(
      getTimeFormatter(
        `local!${customFormat}`,
        grain,
      )(new Date(2026, 11, 7, 8, 35, 5)),
    ).toBe(expected);
    const adaptive = getTimeFormatterForGranularity(grain);
    expect(adaptive.id).toBe(`${customFormat}/${grain}/%H:%M:%S`);
    expect(adaptive.id).toBe(getTimeFormatterForGranularity(grain).id);
    expect(explicit.id).toBe(`${customFormat}/${grain}`);
    expect(adaptive.id).not.toBe(explicit.id);
  },
);

// Jest runs in New York time, five hours behind UTC on these dates.
test.each([
  [TimeGranularity.HOUR, '2024-02-29 19:00:00 — 2024-02-29 19:59:59'],
  [TimeGranularity.DAY, '2024-02-29 19:00:00 — 2024-03-01 18:59:59'],
  [TimeGranularity.WEEK, '2024-02-29 19:00:00 — 2024-03-07 18:59:59'],
  // The clocks changed on March 10.
  [TimeGranularity.MONTH, '2024-02-29 19:00:00 — 2024-03-31 19:59:59'],
  [TimeGranularity.YEAR, '2024-02-29 19:00:00 — 2024-12-31 18:59:59'],
] as const)(
  'shows the whole UTC bucket in local time with %s',
  (grain, expected) => {
    expect(
      getTimeFormatter(
        'local!%Y-%m-%d %H:%M:%S',
        grain,
      )(new Date('2024-03-01T00:00:00Z')),
    ).toBe(expected);
  },
);
