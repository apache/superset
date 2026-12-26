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
  fDuration,
  now,
  epochTimeXHoursAgo,
  epochTimeXDaysAgo,
  epochTimeXYearsAgo,
  extendedDayjs,
} from './dates';

test('extendedDayjs returns dayjs object with extended methods', () => {
  const dayjs = extendedDayjs();
  expect(dayjs).toHaveProperty('utc');
  expect(dayjs).toHaveProperty('calendar');
  expect(dayjs).toHaveProperty('tz');
  expect(dayjs).toHaveProperty('fromNow');
  expect(
    extendedDayjs(
      '05/02/69 1:02:03 PM -05:00',
      'MM/DD/YY H:mm:ss A Z',
    ).toISOString(),
  ).toEqual('1969-05-02T18:02:03.000Z');
  expect(extendedDayjs).toHaveProperty('duration');
  expect(extendedDayjs).toHaveProperty('updateLocale');
});

test('fDuration is a function', () => {
  expect(typeof fDuration).toBe('function');
});

test('fDuration returns a string', () => {
  expect(typeof fDuration(new Date().getTime(), new Date().getTime())).toBe(
    'string',
  );
});

test('fDuration returns the expected output', () => {
  const output = fDuration(1496293608897, 1496293623406);
  expect(output).toBe('00:00:14.509');
});

test('fDuration does not wrap elapsed hours after 24 hours', () => {
  const hourMs = 60 * 60 * 1000;
  expect(fDuration(0, 24 * hourMs)).toBe('24:00:00.000');
  expect(fDuration(0, 25 * hourMs)).toBe('25:00:00.000');
  expect(fDuration(0, 49 * hourMs + 5 * 60 * 1000 + 6789)).toBe('49:05:06.789');
  expect(fDuration(0, 100 * hourMs + 30 * 1000)).toBe('100:00:30.000');
});

test('fDuration preserves custom formats and escaped literals', () => {
  const hourMs = 60 * 60 * 1000;
  expect(fDuration(0, 5 * hourMs + 4000, 'H:mm:ss')).toBe('5:00:04');
  expect(fDuration(0, 25 * hourMs + 4000, 'HH:mm:ss')).toBe('25:00:04');
  expect(fDuration(0, 25 * hourMs + 4000, '[H:] HH:mm:ss')).toBe('H: 25:00:04');
  expect(fDuration(0, 23 * hourMs + 59 * 60 * 1000 + 59999)).toBe(
    '23:59:59.999',
  );
});

test('fDuration handles fractional and negative durations', () => {
  expect(fDuration(0, 1.5)).toBe('00:00:00.001');
  expect(fDuration(5, 0)).toBe('-00:00:00.005');
  expect(fDuration(25 * 60 * 60 * 1000, 0)).toBe('-25:00:00.000');
});

test('now is a function', () => {
  expect(typeof now).toBe('function');
});

test('now returns a number', () => {
  expect(typeof now()).toBe('number');
});

test('epochTimeXHoursAgo is a function', () => {
  expect(typeof epochTimeXHoursAgo).toBe('function');
});

test('epochTimeXHoursAgo returns a number', () => {
  expect(typeof epochTimeXHoursAgo(1)).toBe('number');
});

test('epochTimeXDaysAgo is a function', () => {
  expect(typeof epochTimeXDaysAgo).toBe('function');
});

test('epochTimeXDaysAgo returns a number', () => {
  expect(typeof epochTimeXDaysAgo(1)).toBe('number');
});

test('epochTimeXYearsAgo is a function', () => {
  expect(typeof epochTimeXYearsAgo).toBe('function');
});

test('epochTimeXYearsAgo returns a number', () => {
  expect(typeof epochTimeXYearsAgo(1)).toBe('number');
});
