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
import { buildResampler, MAX_RESAMPLE_BINS } from '../src/resample';

// Expected values below were produced with pandas 3.1
// (`pd.Series(values, index).resample(rule).<method>()`).
const utc = (iso: string) => Date.parse(`${iso}Z`);
const iso = (time: number) => new Date(time).toISOString().slice(0, 16);

const times = [
  utc('2020-01-15T00:00'),
  utc('2020-02-10T00:00'),
  utc('2020-03-31T00:00'),
  utc('2020-03-31T12:00'),
];
const values = [1, 2, 3, 4];

test('month end bins are labelled on the last day and keep that whole day', () => {
  const resampler = buildResampler(times, '1M', 'sum');
  expect(resampler.labels.map(iso)).toEqual([
    '2020-01-31T00:00',
    '2020-02-29T00:00',
    '2020-03-31T00:00',
  ]);
  expect(resampler.apply(values)).toEqual([1, 2, 7]);
});

test('month start bins are labelled on the first day', () => {
  const sum = buildResampler(times, '1MS', 'sum');
  expect(sum.labels.map(iso)).toEqual([
    '2020-01-01T00:00',
    '2020-02-01T00:00',
    '2020-03-01T00:00',
  ]);
  expect(sum.apply(values)).toEqual([1, 2, 7]);
  expect(buildResampler(times, '1MS', 'median').apply(values)).toEqual([
    1, 2, 3.5,
  ]);
});

test('fill methods reindex the series onto the bin labels', () => {
  expect(buildResampler(times, '1MS', 'asfreq').apply(values)).toEqual([
    null,
    null,
    null,
  ]);
  expect(buildResampler(times, '1MS', 'ffill').apply(values)).toEqual([
    null,
    1,
    2,
  ]);
  expect(buildResampler(times, '1MS', 'bfill').apply(values)).toEqual([
    1, 2, 3,
  ]);
  // a month end label at midnight matches the midnight value exactly
  expect(buildResampler(times, '1M', 'asfreq').apply(values)).toEqual([
    null,
    null,
    3,
  ]);
});

test('std and var use the sample estimator and leave sparse bins null', () => {
  const spread = [
    utc('2020-01-10T00:00'),
    utc('2020-01-20T00:00'),
    utc('2020-03-15T00:00'),
  ];
  const spreadValues = [1, 3, 5];
  expect(buildResampler(spread, '1M', 'var').apply(spreadValues)).toEqual([
    2,
    null,
    null,
  ]);
  expect(buildResampler(spread, '1M', 'std').apply(spreadValues)).toEqual([
    Math.sqrt(2),
    null,
    null,
  ]);
});

test('multiples of calendar rules step from the first period', () => {
  const resampler = buildResampler(times, '2M', 'sum');
  expect(resampler.labels.map(iso)).toEqual([
    '2020-01-31T00:00',
    '2020-03-31T00:00',
  ]);
  expect(resampler.apply(values)).toEqual([1, 9]);
  const starts = buildResampler(times, '2MS', 'sum');
  expect(starts.labels.map(iso)).toEqual([
    '2020-01-01T00:00',
    '2020-03-01T00:00',
  ]);
  expect(starts.apply(values)).toEqual([3, 7]);
});

test('fixed-width rules start at midnight of the first day and keep empty bins', () => {
  const daily = [
    utc('2020-01-15T00:00'),
    utc('2020-01-16T00:00'),
    utc('2020-01-30T00:00'),
  ];
  const resampler = buildResampler(daily, '7D', 'sum');
  expect(resampler.labels.map(iso)).toEqual([
    '2020-01-15T00:00',
    '2020-01-22T00:00',
    '2020-01-29T00:00',
  ]);
  expect(resampler.apply([1, 2, 3])).toEqual([3, 0, 3]);
  expect(buildResampler(daily, '7D', 'mean').apply([1, 2, 3])).toEqual([
    1.5,
    null,
    3,
  ]);
});

test('weekly bins end on Sundays', () => {
  const resampler = buildResampler(
    [utc('2020-01-15T00:00'), utc('2020-01-19T00:00'), utc('2020-01-20T00:00')],
    '1W',
    'sum',
  );
  expect(resampler.labels.map(iso)).toEqual([
    '2020-01-19T00:00',
    '2020-01-26T00:00',
  ]);
  expect(resampler.apply([1, 2, 3])).toEqual([3, 3]);
});

test('legacy rule aliases behave like their current pandas names', () => {
  const sub = [utc('2020-01-15T00:00:00'), utc('2020-01-15T00:01:30')];
  expect(buildResampler(sub, '1T', 'sum').apply([1, 2])).toEqual(
    buildResampler(sub, '1min', 'sum').apply([1, 2]),
  );
  expect(buildResampler(times, '1AS', 'sum').labels).toEqual(
    buildResampler(times, '1YS', 'sum').labels,
  );
  expect(buildResampler(times, '1H', 'sum').labels).toEqual(
    buildResampler(times, '1h', 'sum').labels,
  );
  expect(buildResampler(times, '1AS', 'sum').apply(values)).toEqual([10]);
});

test('labels calendar bins in years 0-99 literally, not as 19xx', () => {
  const early = [utc('0050-03-15T00:00'), utc('0051-06-01T00:00')];
  expect(buildResampler(early, '1YS', 'sum').labels.map(iso)).toEqual([
    '0050-01-01T00:00',
    '0051-01-01T00:00',
  ]);
  expect(buildResampler(early, '1YE', 'sum').labels.map(iso)).toEqual([
    '0050-12-31T00:00',
    '0051-12-31T00:00',
  ]);
  expect(
    buildResampler(early.slice(0, 1), '1QE', 'sum').labels.map(iso),
  ).toEqual(['0050-03-31T00:00']);
});

test('rejects rules and methods the legacy engine did not support', () => {
  expect(() => buildResampler(times, '1 fortnight', 'sum')).toThrow(
    'Unsupported resample rule',
  );
  expect(() => buildResampler(times, '1D', 'interpolate')).toThrow(
    "Resample method 'interpolate' is not supported.",
  );
});

test('caps the bin count like the backend MAX_RESAMPLE_ROWS', () => {
  const start = utc('2020-01-01T00:00');
  const second = 1000;
  // exactly MAX_RESAMPLE_BINS one-second bins are allowed
  expect(
    buildResampler(
      [start, start + (MAX_RESAMPLE_BINS - 1) * second],
      '1S',
      'sum',
    ).labels,
  ).toHaveLength(MAX_RESAMPLE_BINS);
  // one more is rejected before any label is built
  expect(() =>
    buildResampler([start, start + MAX_RESAMPLE_BINS * second], '1S', 'sum'),
  ).toThrow('exceeding the limit of 1000000 rows');
  // ~1.58M minute bins over three years
  expect(() =>
    buildResampler([start, utc('2023-01-01T00:00')], '1T', 'asfreq'),
  ).toThrow('exceeding the limit');
  // calendar rules are capped too (~3.3M months up to the last valid date)
  expect(() => buildResampler([0, 8.64e15], '1MS', 'sum')).toThrow(
    'exceeding the limit',
  );
  expect(MAX_RESAMPLE_BINS).toBe(1_000_000);
});

const reducerTimes = [
  utc('2020-01-05T00:00'),
  utc('2020-01-10T00:00'),
  utc('2020-01-20T00:00'),
  utc('2020-03-15T00:00'),
];
// January holds [3, 1, 2] so first, last, min and max all differ;
// February is empty and March holds only [7]
const reducerValues = [3, 1, 2, 7];

test.each([
  ['count', [3, 0, 1]],
  ['first', [3, null, 7]],
  ['last', [2, null, 7]],
  ['min', [1, null, 7]],
  ['max', [3, null, 7]],
])('1M %s reduces each bin with its own reducer', (method, expected) => {
  expect(
    buildResampler(reducerTimes, '1M', method).apply(reducerValues),
  ).toEqual(expected);
});
