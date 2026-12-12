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
  getTimeRangeFormatter,
  LOCAL_PREFIX,
} from '@superset-ui/core';
import createTimeRangeFromGranularity from '../../../src/time-format/utils/createTimeRangeFromGranularity';

const formatString = '%Y-%m-%d %H:%M:%S.%L';
const formatUTCTimeRange = getTimeRangeFormatter(formatString);
const formatLocalTimeRange = getTimeRangeFormatter(
  `${LOCAL_PREFIX}${formatString}`,
);

function testUTC(
  granularity: TimeGranularity,
  year: number,
  month = 0,
  date = 1,
  hours = 0,
  minutes = 0,
  seconds = 0,
) {
  return formatUTCTimeRange(
    createTimeRangeFromGranularity(
      new Date(Date.UTC(year, month, date, hours, minutes, seconds)),
      granularity,
    ),
  );
}

function testLocal(
  granularity: TimeGranularity,
  year: number,
  month = 0,
  date = 1,
  hours = 0,
  minutes = 0,
  seconds = 0,
) {
  return formatLocalTimeRange(
    createTimeRangeFromGranularity(
      new Date(year, month, date, hours, minutes, seconds),
      granularity,
      true,
    ),
  );
}

describe('createTimeRangeFromGranularity(time, granularity, useLocalTime)', () => {
  describe('UTC time', () => {
    test('creates time range according to specified granularity', () => {
      expect(testUTC(TimeGranularity.DATE, 2020, 4, 15)).toEqual(
        '2020-05-15 00:00:00.000 — 2020-05-15 23:59:59.999',
      );
      expect(testUTC(TimeGranularity.SECOND, 2020, 4, 15)).toEqual(
        '2020-05-15 00:00:00.000 — 2020-05-15 00:00:00.999',
      );
      expect(testUTC(TimeGranularity.MINUTE, 2020, 4, 15)).toEqual(
        '2020-05-15 00:00:00.000 — 2020-05-15 00:00:59.999',
      );
      expect(testUTC(TimeGranularity.FIVE_MINUTES, 2020, 4, 15)).toEqual(
        '2020-05-15 00:00:00.000 — 2020-05-15 00:04:59.999',
      );
      expect(testUTC(TimeGranularity.TEN_MINUTES, 2020, 4, 15)).toEqual(
        '2020-05-15 00:00:00.000 — 2020-05-15 00:09:59.999',
      );
      expect(testUTC(TimeGranularity.FIFTEEN_MINUTES, 2020, 4, 15)).toEqual(
        '2020-05-15 00:00:00.000 — 2020-05-15 00:14:59.999',
      );
      expect(testUTC(TimeGranularity.THIRTY_MINUTES, 2020, 4, 15)).toEqual(
        '2020-05-15 00:00:00.000 — 2020-05-15 00:29:59.999',
      );
      expect(testUTC(TimeGranularity.HOUR, 2020, 4, 15)).toEqual(
        '2020-05-15 00:00:00.000 — 2020-05-15 00:59:59.999',
      );
      expect(testUTC(TimeGranularity.DAY, 2020, 4, 15)).toEqual(
        '2020-05-15 00:00:00.000 — 2020-05-15 23:59:59.999',
      );
      expect(testUTC(TimeGranularity.WEEK, 2020, 4, 15)).toEqual(
        '2020-05-15 00:00:00.000 — 2020-05-21 23:59:59.999',
      );
      expect(
        testUTC(TimeGranularity.WEEK_STARTING_SUNDAY, 2020, 4, 17),
      ).toEqual('2020-05-17 00:00:00.000 — 2020-05-23 23:59:59.999');
      expect(
        testUTC(TimeGranularity.WEEK_STARTING_MONDAY, 2020, 4, 18),
      ).toEqual('2020-05-18 00:00:00.000 — 2020-05-24 23:59:59.999');
      expect(
        testUTC(TimeGranularity.WEEK_ENDING_SATURDAY, 2020, 4, 16),
      ).toEqual('2020-05-10 00:00:00.000 — 2020-05-16 23:59:59.999');
      expect(testUTC(TimeGranularity.WEEK_ENDING_SUNDAY, 2020, 4, 17)).toEqual(
        '2020-05-11 00:00:00.000 — 2020-05-17 23:59:59.999',
      );
      expect(testUTC(TimeGranularity.MONTH, 2020, 4, 1)).toEqual(
        '2020-05-01 00:00:00.000 — 2020-05-31 23:59:59.999',
      );
      expect(testUTC(TimeGranularity.MONTH, 2020, 11, 1)).toEqual(
        '2020-12-01 00:00:00.000 — 2020-12-31 23:59:59.999',
      );
      expect(testUTC(TimeGranularity.QUARTER, 2020, 3, 1)).toEqual(
        '2020-04-01 00:00:00.000 — 2020-06-30 23:59:59.999',
      );
      expect(testUTC(TimeGranularity.QUARTER, 2020, 9, 1)).toEqual(
        '2020-10-01 00:00:00.000 — 2020-12-31 23:59:59.999',
      );
      expect(testUTC(TimeGranularity.YEAR, 2020, 0, 1)).toEqual(
        '2020-01-01 00:00:00.000 — 2020-12-31 23:59:59.999',
      );
    });
  });
  describe('Local time', () => {
    test('creates time range according to specified granularity', () => {
      expect(testLocal(TimeGranularity.DATE, 2020, 4, 15)).toEqual(
        '2020-05-15 00:00:00.000 — 2020-05-15 23:59:59.999',
      );
      expect(testLocal(TimeGranularity.SECOND, 2020, 4, 15)).toEqual(
        '2020-05-15 00:00:00.000 — 2020-05-15 00:00:00.999',
      );
      expect(testLocal(TimeGranularity.MINUTE, 2020, 4, 15)).toEqual(
        '2020-05-15 00:00:00.000 — 2020-05-15 00:00:59.999',
      );
      expect(testLocal(TimeGranularity.FIVE_MINUTES, 2020, 4, 15)).toEqual(
        '2020-05-15 00:00:00.000 — 2020-05-15 00:04:59.999',
      );
      expect(testLocal(TimeGranularity.TEN_MINUTES, 2020, 4, 15)).toEqual(
        '2020-05-15 00:00:00.000 — 2020-05-15 00:09:59.999',
      );
      expect(testLocal(TimeGranularity.FIFTEEN_MINUTES, 2020, 4, 15)).toEqual(
        '2020-05-15 00:00:00.000 — 2020-05-15 00:14:59.999',
      );
      expect(testLocal(TimeGranularity.THIRTY_MINUTES, 2020, 4, 15)).toEqual(
        '2020-05-15 00:00:00.000 — 2020-05-15 00:29:59.999',
      );
      expect(testLocal(TimeGranularity.HOUR, 2020, 4, 15)).toEqual(
        '2020-05-15 00:00:00.000 — 2020-05-15 00:59:59.999',
      );
      expect(testLocal(TimeGranularity.DAY, 2020, 4, 15)).toEqual(
        '2020-05-15 00:00:00.000 — 2020-05-15 23:59:59.999',
      );
      expect(testLocal(TimeGranularity.WEEK, 2020, 4, 15)).toEqual(
        '2020-05-15 00:00:00.000 — 2020-05-21 23:59:59.999',
      );
      expect(
        testLocal(TimeGranularity.WEEK_STARTING_SUNDAY, 2020, 4, 17),
      ).toEqual('2020-05-17 00:00:00.000 — 2020-05-23 23:59:59.999');
      expect(
        testLocal(TimeGranularity.WEEK_STARTING_MONDAY, 2020, 4, 18),
      ).toEqual('2020-05-18 00:00:00.000 — 2020-05-24 23:59:59.999');
      expect(
        testLocal(TimeGranularity.WEEK_ENDING_SATURDAY, 2020, 4, 16),
      ).toEqual('2020-05-10 00:00:00.000 — 2020-05-16 23:59:59.999');
      expect(
        testLocal(TimeGranularity.WEEK_ENDING_SUNDAY, 2020, 4, 17),
      ).toEqual('2020-05-11 00:00:00.000 — 2020-05-17 23:59:59.999');
      expect(testLocal(TimeGranularity.MONTH, 2020, 4, 1)).toEqual(
        '2020-05-01 00:00:00.000 — 2020-05-31 23:59:59.999',
      );
      expect(testLocal(TimeGranularity.MONTH, 2020, 11, 1)).toEqual(
        '2020-12-01 00:00:00.000 — 2020-12-31 23:59:59.999',
      );
      expect(testLocal(TimeGranularity.QUARTER, 2020, 3, 1)).toEqual(
        '2020-04-01 00:00:00.000 — 2020-06-30 23:59:59.999',
      );
      expect(testLocal(TimeGranularity.QUARTER, 2020, 9, 1)).toEqual(
        '2020-10-01 00:00:00.000 — 2020-12-31 23:59:59.999',
      );
      expect(testLocal(TimeGranularity.YEAR, 2020, 0, 1)).toEqual(
        '2020-01-01 00:00:00.000 — 2020-12-31 23:59:59.999',
      );
    });
  });
});

test.each([
  [TimeGranularity.FIVE_SECONDS, '2020-05-15 00:00:04.999'],
  [TimeGranularity.THIRTY_SECONDS, '2020-05-15 00:00:29.999'],
  [TimeGranularity.HALF_HOUR, '2020-05-15 00:29:59.999'],
  [TimeGranularity.SIX_HOURS, '2020-05-15 05:59:59.999'],
  [TimeGranularity.QUARTER_YEAR, '2020-06-30 23:59:59.999'],
] as const)('creates inclusive UTC and local ranges for %s', (grain, end) => {
  const expected = `2020-05-15 00:00:00.000 — ${end}`;
  expect(testUTC(grain, 2020, 4, 15)).toBe(expected);
  expect(testLocal(grain, 2020, 4, 15)).toBe(expected);
});

test('quarter-year ranges end at the next quarter or year boundary', () => {
  for (const format of [testUTC, testLocal]) {
    expect(format(TimeGranularity.QUARTER_YEAR, 2020, 3, 1)).toBe(
      '2020-04-01 00:00:00.000 — 2020-06-30 23:59:59.999',
    );
    expect(format(TimeGranularity.QUARTER_YEAR, 2020, 9, 1)).toBe(
      '2020-10-01 00:00:00.000 — 2020-12-31 23:59:59.999',
    );
  }
});

test.each([
  [TimeGranularity.HALF_HOUR, TimeGranularity.THIRTY_MINUTES],
  [TimeGranularity.QUARTER_YEAR, TimeGranularity.QUARTER],
] as const)(
  '%s and %s produce equivalent UTC and local ranges',
  (alias, grain) => {
    for (const format of [testUTC, testLocal]) {
      expect(format(alias, 2020, 9, 1)).toBe(format(grain, 2020, 9, 1));
    }
  },
);
