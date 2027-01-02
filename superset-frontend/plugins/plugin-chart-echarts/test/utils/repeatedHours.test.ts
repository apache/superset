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

import { getRepeatedHourAxis } from '../../src/utils/repeatedHours';

const at = (time: string) => Date.parse(`2026-${time}Z`);
const zones = { column_timezones: { ts: 'America/New_York' } };
const instants = {
  ...zones,
  instant_columns: ['ts'],
  // 00:00, both 01:00, and 02:00.
  data: ['11-01T04:00', '11-01T05:00', '11-01T06:00', '11-01T07:00'].map(
    time => ({ ts: at(time), n: 1 }),
  ),
};
const format = (value: number | string) =>
  new Date(value).toISOString().slice(11, 16);

test('gives both hours a place, and names their offset', () => {
  const axis = getRepeatedHourAxis([instants], 'ts')!;
  const places = axis.data[0].map(row => row.ts as number);
  expect(places).toEqual(
    ['11-01T00:00', '11-01T01:00', '11-01T02:00', '11-01T03:00'].map(at),
  );
  expect(places.map(axis.withOffset(format))).toEqual([
    '00:00',
    '01:00 -04:00',
    '01:00 -05:00',
    '02:00',
  ]);
  expect(places.map(axis.toWallTime)).toEqual(
    ['11-01T00:00', '11-01T01:00', '11-01T01:00', '11-01T02:00'].map(at),
  );
});

test('names the hour that is shown twice in the title of the axis', () => {
  const title = (times: string[]) =>
    getRepeatedHourAxis(
      [{ ...instants, data: times.map(time => ({ ts: at(time) })) }],
      'ts',
    )!.zoneTitle;
  expect(title(['11-01T06:30', '11-01T05:00', '11-01T05:30'])).toBe(
    'America/New_York, 01:00 twice: -04:00, -05:00',
  );
  // Only one of the two is in the chart.
  expect(title(['11-01T04:00', '11-01T05:00'])).toBe('America/New_York');
  expect(title([])).toBe('America/New_York');
});

test.each([
  // Clocks go back by half an hour, from 02:00 to 01:30.
  ['Australia/Lord_Howe', ['04-04T14:45', '04-04T15:15'], '01:30'],
  // Rows do not have to start with the repeated hour.
  ['America/New_York', ['11-01T05:45', '11-01T06:45'], '01:00'],
])('names the start of the repeated time in %s', (timezone, times, start) => {
  const query = {
    column_timezones: { ts: timezone },
    instant_columns: ['ts'],
    data: times.map(time => ({ ts: at(time) })),
  };
  expect(getRepeatedHourAxis([query], 'ts')!.zoneTitle).toContain(
    `${timezone}, ${start} twice: `,
  );
});

test('reads the values of a category axis', () => {
  const axis = getRepeatedHourAxis([instants], 'ts')!;
  const place = String(at('11-01T02:00'));
  expect(axis.withOffset(format)(place)).toBe('01:00 -05:00');
  expect(axis.toWallTime(place)).toBe(String(at('11-01T01:00')));
  expect(axis.toWallTime('San Francisco')).toBe('San Francisco');
  expect(axis.toWallTime(undefined)).toBeUndefined();
});

test('puts a query without a repeated hour on the same axis', () => {
  const local = { ...zones, data: [{ ts: at('11-01T02:00') }, { ts: null }] };
  const axis = getRepeatedHourAxis([local, instants], 'ts')!;
  expect(axis.data[0]).toEqual([{ ts: at('11-01T03:00') }, { ts: null }]);
  expect(axis.toWallTime(at('11-01T03:00'))).toBe(at('11-01T02:00'));
});

test('leaves other charts alone', () => {
  expect(getRepeatedHourAxis([{ ...zones, data: [] }], 'ts')).toBeUndefined();
  expect(getRepeatedHourAxis([instants], 'other')).toBeUndefined();
});

test('shows UTC when the browser does not know the time zone', () => {
  const unknown = { ...instants, column_timezones: { ts: 'Not/A_Zone' } };
  const axis = getRepeatedHourAxis([unknown], 'ts')!;
  expect(axis.timezone).toBe('UTC');
  expect(axis.zoneTitle).toBe('UTC');
  expect(axis.data[0]).toEqual(instants.data);
  expect(
    axis.data[0].map(row => axis.withOffset(format)(row.ts as number)),
  ).toEqual(['04:00', '05:00', '06:00', '07:00']);
});
