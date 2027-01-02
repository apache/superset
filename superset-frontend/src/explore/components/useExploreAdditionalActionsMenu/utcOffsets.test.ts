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
import { DateWithFormatter } from '@superset-ui/core';
import {
  localTimeWithOffset,
  withInstantsAsText,
  withUtcOffsets,
} from './utcOffsets';

const NEW_YORK = 'America/New_York';

test.each([
  ['2026-12-04T14:31:00Z', NEW_YORK, '2026-12-04 14:31:00-05:00'],
  ['2026-07-04T14:31:00.500Z', NEW_YORK, '2026-07-04 14:31:00.500000-04:00'],
  ['2026-07-04T00:00:00Z', 'Asia/Kolkata', '2026-07-04 00:00:00+05:30'],
  ['2026-07-04T00:00:00Z', 'UTC', '2026-07-04 00:00:00+00:00'],
  // Clocks go back at 02:00 on November 1, so 01:30 has two offsets.
  ['2026-11-01T00:30:00Z', NEW_YORK, '2026-11-01 00:30:00-04:00'],
  ['2026-11-01T01:30:00Z', NEW_YORK, '2026-11-01 01:30:00'],
  ['2026-11-01T02:00:00Z', NEW_YORK, '2026-11-01 02:00:00-05:00'],
  // Clocks go forward at 02:00 on March 8.
  ['2026-03-08T01:59:00Z', NEW_YORK, '2026-03-08 01:59:00-05:00'],
  ['2026-03-08T03:00:00Z', NEW_YORK, '2026-03-08 03:00:00-04:00'],
  // A day that starts at 01:00.
  ['2026-09-06T00:00:00Z', 'America/Santiago', '2026-09-06 00:00:00-04:00'],
  ['2026-07-04T00:00:00Z', 'Not/A_Zone', '2026-07-04 00:00:00'],
])('writes %s in %s as %s', (wall, timezone, expected) => {
  expect(localTimeWithOffset(Date.parse(wall), timezone)).toBe(expected);
});

test('adds offsets to the times of the dataset only', () => {
  const noon = Date.parse('2026-12-04T12:00:00Z');
  const empty = new DateWithFormatter(null);
  const day = new Date(noon);
  const rows = [
    { ts: new DateWithFormatter(noon), day, n: 1 },
    { ts: empty, day, n: 2 },
    { ts: null, day, n: 3 },
  ];
  expect(withUtcOffsets(rows, { column_timezones: { ts: NEW_YORK } })).toEqual([
    { ts: '2026-12-04 12:00:00-05:00', day, n: 1 },
    { ts: empty, day, n: 2 },
    { ts: null, day, n: 3 },
  ]);
  expect(withUtcOffsets(rows)).toBe(rows);
});

test('tells the two hours apart in the table of a chart', () => {
  const data = ['2026-11-01T05:00Z', '2026-11-01T06:00Z'].map(time => ({
    ts: Date.parse(time),
    n: 1,
  }));
  const zones = { column_timezones: { ts: NEW_YORK } };
  expect(
    withInstantsAsText({ ...zones, instant_columns: ['ts'], data }),
  ).toEqual([
    { ts: '2026-11-01 01:00:00-04:00', n: 1 },
    { ts: '2026-11-01 01:00:00-05:00', n: 1 },
  ]);
  expect(withInstantsAsText({ ...zones, data })).toBe(data);
  // A browser that does not know the zone shows UTC.
  expect(
    withInstantsAsText({
      column_timezones: { ts: 'Not/A_Zone' },
      instant_columns: ['ts'],
      data: data.slice(0, 1),
    }),
  ).toEqual([{ ts: '2026-11-01 05:00:00+00:00', n: 1 }]);
  const noTime = [{ ts: NaN, n: 1 }];
  expect(
    withInstantsAsText({ ...zones, instant_columns: ['ts'], data: noTime }),
  ).toEqual(noTime);
});

test('starts a bucket longer than an hour at the first of two midnights', () => {
  // Clocks in Havana go back from 01:00 to 00:00 on November 1.
  const rows = [
    { day: Date.parse('2026-11-01'), ts: Date.parse('2026-11-01') },
  ];
  const zone = 'America/Havana';
  expect(
    withUtcOffsets(rows, {
      column_timezones: { day: zone, ts: zone },
      long_bucket_columns: ['day'],
    }),
  ).toEqual([{ day: '2026-11-01 00:00:00-04:00', ts: '2026-11-01 00:00:00' }]);
});
