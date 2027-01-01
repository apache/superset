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
import transformData from '../src/transformData';

const t1 = 1704067200000;
const t2 = 1704153600000;

const base = {
  groupbyLabels: ['gender', 'state'],
  metricLabels: ['sum__num'],
};

const records = [
  { __timestamp: t1, gender: 'boy', state: 'CA', sum__num: 10 },
  { __timestamp: t1, gender: 'boy', state: 'NY', sum__num: 20 },
  { __timestamp: t1, gender: 'girl', state: 'CA', sum__num: 30 },
  { __timestamp: t2, gender: 'boy', state: 'CA', sum__num: 40 },
];

test('builds the summed hierarchy for the not-time option', () => {
  const data = transformData(records, {
    ...base,
    timeSeriesOption: 'not_time',
  });
  expect(data).toHaveLength(1);
  const [root] = data;
  expect(root.name).toEqual('sum__num');
  expect(root.val).toEqual(100);
  expect(root.children.map(child => [child.name, child.val])).toEqual([
    ['boy', 70],
    ['girl', 30],
  ]);
  // deeper levels carry the dim path in the name
  expect(
    root.children[0].children.map(child => [child.name, child.val]),
  ).toEqual([
    [['boy', 'CA'], 50],
    [['boy', 'NY'], 20],
  ]);
});

test('averages instead of sums for agg_mean', () => {
  const data = transformData(records, {
    ...base,
    timeSeriesOption: 'agg_mean',
  });
  expect(data[0].val).toEqual(25);
  expect(data[0].children[0].val).toBeCloseTo(70 / 3);
});

test('compares the last period against the first for point_diff', () => {
  const data = transformData(records, {
    ...base,
    timeSeriesOption: 'point_diff',
  });
  // until = t2 (40), since = t1 (60)
  expect(data[0].val).toEqual(40 - 60);
  const boy = data[0].children.find(child => child.name === 'boy')!;
  expect(boy.val).toEqual(40 - 30);
  // girl has no rows at t2 -> treated as 0
  const girl = data[0].children.find(child => child.name === 'girl')!;
  expect(girl.val).toEqual(0 - 30);
});

test('uses the timestamp as the first level for time_series', () => {
  const data = transformData(records, {
    ...base,
    timeSeriesOption: 'time_series',
  });
  expect(data[0].children.map(child => child.name)).toEqual([t1, t2]);
  expect(data[0].children[0].val).toEqual(60);
  expect(
    data[0].children[0].children.map(child => [child.name, child.val]),
  ).toEqual([
    [[t1, 'boy'], 30],
    [[t1, 'girl'], 30],
  ]);
});

test('nests metric -> time -> groups for period analysis', () => {
  const data = transformData(records, {
    ...base,
    timeSeriesOption: 'adv_anal',
  });
  expect(data[0].name).toEqual('sum__num');
  expect(data[0].val).toBeUndefined();
  expect(data[0].children.map(child => [child.name, child.val])).toEqual([
    [t1, 60],
    [t2, 40],
  ]);
  const [firstTime] = data[0].children;
  expect(firstTime.children.map(child => [child.name, child.val])).toEqual([
    ['boy', 30],
    ['girl', 30],
  ]);
  // missing combinations are pivot-filled with 0
  const [, secondTime] = data[0].children;
  expect(secondTime.children.map(child => [child.name, child.val])).toEqual([
    ['boy', 40],
    ['girl', 0],
  ]);
});

test('applies cumulative sums in period analysis', () => {
  const data = transformData(records, {
    ...base,
    timeSeriesOption: 'adv_anal',
    rollingType: 'cumsum',
  });
  expect(data[0].children.map(child => child.val)).toEqual([60, 100]);
});

test('normalizes each period when contribution is on', () => {
  const data = transformData(records, {
    ...base,
    groupbyLabels: ['gender'],
    timeSeriesOption: 'adv_anal',
    contribution: true,
  });
  const [firstTime] = data[0].children;
  expect(firstTime.children.map(child => child.val)).toEqual([0.5, 0.5]);
});

test('returns an empty hierarchy for empty results', () => {
  expect(
    transformData([], { ...base, timeSeriesOption: 'point_diff' }),
  ).toEqual([]);
});

test('requires at least one groupby', () => {
  expect(() => transformData(records, { ...base, groupbyLabels: [] })).toThrow(
    'groupby',
  );
});

const day = (iso: string) => Date.parse(`${iso}T00:00:00Z`);
const dailyRecords = [
  { __timestamp: day('2020-01-15'), gender: 'boy', sum__num: 1 },
  { __timestamp: day('2020-01-20'), gender: 'girl', sum__num: 2 },
  { __timestamp: day('2020-02-03'), gender: 'boy', sum__num: 4 },
  { __timestamp: day('2020-03-31'), gender: 'girl', sum__num: 8 },
];

test('resamples every level of the period analysis like process_data', () => {
  const data = transformData(dailyRecords, {
    ...base,
    groupbyLabels: ['gender'],
    timeSeriesOption: 'adv_anal',
    resampleRule: '1MS',
    resampleMethod: 'sum',
  });
  expect(data[0].children.map(child => [child.name, child.val])).toEqual([
    [day('2020-01-01'), 3],
    [day('2020-02-01'), 4],
    [day('2020-03-01'), 8],
  ]);
  expect(
    data[0].children.map(month =>
      month.children.map(child => [child.name, child.val]),
    ),
  ).toEqual([
    [
      ['boy', 1],
      ['girl', 2],
    ],
    [
      ['boy', 4],
      ['girl', 0],
    ],
    [
      ['boy', 0],
      ['girl', 8],
    ],
  ]);
});

test('applies the rolling window after resampling', () => {
  const data = transformData(dailyRecords, {
    ...base,
    groupbyLabels: ['gender'],
    timeSeriesOption: 'adv_anal',
    resampleRule: '1MS',
    resampleMethod: 'sum',
    rollingType: 'cumsum',
  });
  expect(data[0].children.map(child => child.val)).toEqual([3, 7, 15]);
});

test('leaves empty bins null for methods that have no value there', () => {
  const data = transformData(dailyRecords, {
    ...base,
    groupbyLabels: ['gender'],
    timeSeriesOption: 'adv_anal',
    resampleRule: '1MS',
    resampleMethod: 'asfreq',
  });
  // no source timestamp falls on a month start
  expect(data[0].children.map(child => child.val)).toEqual([null, null, null]);
});

test('ignores a resample rule without a method, like the legacy engine', () => {
  const withRuleOnly = transformData(dailyRecords, {
    ...base,
    groupbyLabels: ['gender'],
    timeSeriesOption: 'adv_anal',
    resampleRule: '1MS',
    resampleMethod: null,
  });
  const untouched = transformData(dailyRecords, {
    ...base,
    groupbyLabels: ['gender'],
    timeSeriesOption: 'adv_anal',
  });
  expect(withRuleOnly).toEqual(untouched);
  expect(untouched[0].children).toHaveLength(4);
});

test('only resamples in period analysis', () => {
  const options = {
    ...base,
    groupbyLabels: ['gender'],
    resampleRule: '1MS',
    resampleMethod: 'sum',
  };
  expect(
    transformData(dailyRecords, {
      ...options,
      timeSeriesOption: 'time_series',
    }),
  ).toEqual(
    transformData(dailyRecords, {
      ...base,
      groupbyLabels: ['gender'],
      timeSeriesOption: 'time_series',
    }),
  );
});

test('drops rows without a timestamp before resampling', () => {
  const data = transformData(
    [
      { __timestamp: day('2020-01-15'), gender: 'boy', sum__num: 1 },
      { __timestamp: null, gender: 'girl', sum__num: 16 },
      { __timestamp: day('2020-01-16'), gender: 'girl', sum__num: 2 },
    ],
    {
      ...base,
      groupbyLabels: ['gender'],
      timeSeriesOption: 'adv_anal',
      resampleRule: '1D',
      resampleMethod: 'sum',
    },
  );
  expect(data[0].children.map(child => [child.name, child.val])).toEqual([
    [day('2020-01-15'), 1],
    [day('2020-01-16'), 2],
  ]);
});

test('drops rows without a timestamp from point comparisons', () => {
  const data = transformData(
    [
      { __timestamp: null, gender: 'boy', sum__num: 100 },
      { __timestamp: day('2020-01-15'), gender: 'boy', sum__num: 1 },
      { __timestamp: day('2020-01-16'), gender: 'boy', sum__num: 3 },
    ],
    { ...base, groupbyLabels: ['gender'], timeSeriesOption: 'point_diff' },
  );
  expect(data.map(node => [node.name, node.val])).toEqual([['sum__num', 2]]);
});

test('returns an empty hierarchy when no row has a timestamp', () => {
  const nullRecords = [
    { __timestamp: null, gender: 'boy', sum__num: 1 },
    { __timestamp: null, gender: 'girl', sum__num: 2 },
  ];
  const options = { ...base, groupbyLabels: ['gender'] };
  expect(
    transformData(nullRecords, {
      ...options,
      timeSeriesOption: 'adv_anal',
      resampleRule: '1D',
      resampleMethod: 'sum',
    }),
  ).toEqual([]);
  expect(
    transformData(nullRecords, { ...options, timeSeriesOption: 'point_diff' }),
  ).toEqual([]);
});

// Raman's example: 1D + asfreq leaves 01-16 and 01-17 empty
const sparseRecords = [
  { __timestamp: day('2020-01-15'), gender: 'boy', sum__num: 1 },
  { __timestamp: day('2020-01-18'), gender: 'boy', sum__num: 2 },
];

test('cumsum keeps empty bins empty and skips them in the total', () => {
  const data = transformData(sparseRecords, {
    ...base,
    groupbyLabels: ['gender'],
    timeSeriesOption: 'adv_anal',
    resampleRule: '1D',
    resampleMethod: 'asfreq',
    rollingType: 'cumsum',
  });
  // pandas: Series([1, NaN, NaN, 2]).cumsum() -> [1, NaN, NaN, 3]
  expect(data[0].children.map(child => child.val)).toEqual([1, null, null, 3]);
});

test('cumsum leaves leading empty bins empty', () => {
  const data = transformData(dailyRecords, {
    ...base,
    groupbyLabels: ['gender'],
    timeSeriesOption: 'adv_anal',
    resampleRule: '1MS',
    resampleMethod: 'asfreq',
    rollingType: 'cumsum',
  });
  expect(data[0].children.map(child => child.val)).toEqual([null, null, null]);
});

test('rolling sum over only empty bins is null when min_periods is 0', () => {
  const data = transformData(sparseRecords, {
    ...base,
    groupbyLabels: ['gender'],
    timeSeriesOption: 'adv_anal',
    resampleRule: '1D',
    resampleMethod: 'asfreq',
    rollingType: 'sum',
    rollingPeriods: 2,
  });
  // a window over only empty bins measured nothing: null, not an
  // invented 0 (Series([1, NaN, NaN, 2]) with window 2, min_periods 0)
  expect(data[0].children.map(child => child.val)).toEqual([1, 1, null, 2]);
  const mean = transformData(sparseRecords, {
    ...base,
    groupbyLabels: ['gender'],
    timeSeriesOption: 'adv_anal',
    resampleRule: '1D',
    resampleMethod: 'asfreq',
    rollingType: 'mean',
    rollingPeriods: 2,
  });
  expect(mean[0].children.map(child => child.val)).toEqual([1, 1, null, 2]);
});
