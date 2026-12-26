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
import { QueryFormData } from '@superset-ui/core';
import buildQuery from '../../src/TimePivot/buildQuery';
import transformData, {
  rollback,
  shiftByMonths,
} from '../../src/TimePivot/transformData';

test('buildQuery builds a timeseries query with the single metric', () => {
  const formData: QueryFormData = {
    datasource: '5__table',
    granularity_sqla: 'ds',
    time_range: 'Last quarter',
    viz_type: 'time_pivot',
    metric: 'sum__num',
    freq: 'W-MON',
  };
  const [query] = buildQuery(formData).queries;
  expect(query.metrics).toEqual(['sum__num']);
  expect(query.is_timeseries).toBe(true);
});

const wed = Date.UTC(2024, 0, 10, 15, 30); // Wednesday 2024-01-10
test.each([
  ['W-MON', Date.UTC(2024, 0, 8)],
  ['52W-MON', Date.UTC(2024, 0, 8)],
  ['W-SUN', Date.UTC(2024, 0, 7)],
  ['D', Date.UTC(2024, 0, 10)],
  ['AS', Date.UTC(2024, 0, 1)],
  ['QS', Date.UTC(2024, 0, 1)],
  ['MS', Date.UTC(2024, 0, 1)],
])('TimePivot rollback rolls back to the %s period start', (freq, expected) => {
  expect(rollback(wed, freq as string)).toEqual(expected);
});

test('TimePivot rollback rolls back to the most recent month end for M', () => {
  expect(rollback(wed, 'M')).toEqual(Date.UTC(2023, 11, 31));
  expect(rollback(Date.UTC(2024, 0, 31), 'M')).toEqual(Date.UTC(2024, 0, 31));
});

const mon1 = Date.UTC(2024, 0, 1); // Monday
const tue1 = Date.UTC(2024, 0, 2);
const mon2 = Date.UTC(2024, 0, 8); // next Monday
const tue2 = Date.UTC(2024, 0, 9);

test('TimePivot transformData pivots periods onto the latest period axis with ranks', () => {
  const data = transformData(
    [
      { __timestamp: mon1, sum__num: 1 },
      { __timestamp: tue1, sum__num: 2 },
      { __timestamp: mon2, sum__num: 3 },
      { __timestamp: tue2, sum__num: 4 },
    ],
    'sum__num',
    'W-MON',
  );
  expect(data.map(series => series.key)).toEqual(['-1', 'current']);
  const [previous, current] = data;
  expect(previous.rank).toEqual(1);
  expect(previous.perc).toEqual(0.5);
  expect(current.rank).toEqual(0);
  expect(current.perc).toEqual(1);
  // the older week is shifted onto the current week's timestamps
  expect(previous.values).toEqual([
    { x: mon2, y: 1 },
    { x: tue2, y: 2 },
  ]);
  expect(current.values).toEqual([
    { x: mon2, y: 3 },
    { x: tue2, y: 4 },
  ]);
});

test('TimePivot transformData returns an empty list for empty input', () => {
  expect(transformData([], 'sum__num', 'W-MON')).toEqual([]);
});

test('limits to the N most recent periods, clamped to what exists', () => {
  const WEEK = 7 * 24 * 3600 * 1000;
  const M1 = 1578268800000;
  const records = [0, 1, 2, 3].map(i => ({
    __timestamp: M1 + i * WEEK,
    m: 10 + i,
  }));
  const limited = transformData(records, 'm', 'W-MON', 2);
  expect(limited.map(s => s.key).sort()).toEqual(['-1', 'current']);
  // clamped: asking for more than available keeps them all
  expect(transformData(records, 'm', 'W-MON', 99)).toHaveLength(4);
});

const DAY = 24 * 3600 * 1000;

const monthStarts = (fromYear: number, count: number) =>
  Array.from({ length: count }, (_, i) => Date.UTC(fromYear, i, 1));

const isStrictlyIncreasing = (xs: number[]) =>
  xs.every((x, i) => i === 0 || x > xs[i - 1]);

test('monthly data by year keeps every point and lines up months across a leap year', () => {
  // 2003-01 to 2005-05, so 2004 (a leap year) sits between two common years
  const records = monthStarts(2003, 29).map((timestamp, i) => ({
    __timestamp: timestamp,
    m: i + 1,
  }));
  const data = transformData(records, 'm', 'AS');
  const byKey = Object.fromEntries(data.map(s => [s.key, s]));
  expect(Object.keys(byKey).sort()).toEqual(['-1', '-2', 'current']);

  // each line has only its own months, so no null splits the line
  expect(byKey['-2'].values).toHaveLength(12);
  expect(byKey['-1'].values).toHaveLength(12);
  expect(byKey.current.values).toHaveLength(5);
  data.forEach(s => expect(s.values.every(({ y }) => y != null)).toBe(true));

  // the same month lands on the same x in every year
  const months2005 = monthStarts(2005, 12);
  expect(byKey['-2'].values.map(({ x }) => x)).toEqual(months2005);
  expect(byKey['-1'].values.map(({ x }) => x)).toEqual(months2005);
  expect(byKey.current.values.map(({ x }) => x)).toEqual(
    months2005.slice(0, 5),
  );
  expect(byKey['-1'].values[2]).toEqual({ x: Date.UTC(2005, 2, 1), y: 15 });
});

test('weekly data by year keeps every point in order', () => {
  const WEEK = 7 * DAY;
  const start = Date.UTC(2023, 0, 2); // a Monday
  const records = Array.from({ length: 80 }, (_, i) => ({
    __timestamp: start + i * WEEK,
    m: i,
  }));
  const data = transformData(records, 'm', 'AS');
  const counts = Object.fromEntries(data.map(s => [s.key, s.values.length]));
  expect(counts).toEqual({ '-1': 52, current: 28 });
  data.forEach(s => {
    expect(s.values.every(({ y }) => y != null)).toBe(true);
    expect(isStrictlyIncreasing(s.values.map(({ x }) => x))).toBe(true);
  });
});

test('a null or NaN in the data still shows as a gap in its own line', () => {
  const records = monthStarts(2023, 15).map((timestamp, i) => ({
    __timestamp: timestamp,
    m: i === 5 ? null : i === 7 ? Number.NaN : i,
  }));
  const data = transformData(records, 'm', 'AS');
  const previous = data.find(s => s.key === '-1')!;
  expect(previous.values).toHaveLength(12);
  expect(previous.values[5]).toEqual({ x: Date.UTC(2024, 5, 1), y: null });
  expect(previous.values[7]).toEqual({ x: Date.UTC(2024, 7, 1), y: null });
});

test('Feb 29 gets its own x between Feb 28 and Mar 1 of a common year', () => {
  const records = [
    { __timestamp: Date.UTC(2024, 1, 28), m: 1 },
    { __timestamp: Date.UTC(2024, 1, 29), m: 2 },
    { __timestamp: Date.UTC(2024, 2, 1), m: 3 },
    { __timestamp: Date.UTC(2025, 1, 28), m: 4 },
    { __timestamp: Date.UTC(2025, 2, 1), m: 5 },
  ];
  const data = transformData(records, 'm', 'AS');
  const previous = data.find(s => s.key === '-1')!;
  const xs = previous.values.map(({ x }) => x);
  expect(xs).toHaveLength(3);
  expect(xs[0]).toEqual(Date.UTC(2025, 1, 28));
  expect(xs[2]).toEqual(Date.UTC(2025, 2, 1));
  expect(xs[1]).toBeGreaterThan(xs[0]);
  expect(xs[1]).toBeLessThan(xs[2]);
});

test('month-end days of a long month stay distinct when shifted onto a short one', () => {
  // freq MS: Jan 29-31 shift onto February, which has only 28 days in 2023
  const records = [28, 29, 30, 31].map(day => ({
    __timestamp: Date.UTC(2023, 0, day),
    m: day,
  }));
  records.push({ __timestamp: Date.UTC(2023, 1, 28), m: 0 });
  const data = transformData(records, 'm', 'MS');
  const previous = data.find(s => s.key === '-1')!;
  const xs = previous.values.map(({ x }) => x);
  expect(xs[0]).toEqual(Date.UTC(2023, 1, 28));
  expect(isStrictlyIncreasing(xs)).toBe(true);
  expect(xs[3]).toBeLessThan(Date.UTC(2023, 2, 1));
});

test.each([
  [
    'A',
    [Date.UTC(2022, 11, 31), Date.UTC(2023, 5, 30), Date.UTC(2023, 11, 31)],
  ],
  ['Q', [Date.UTC(2023, 2, 31), Date.UTC(2023, 4, 15), Date.UTC(2023, 5, 30)]],
  ['M', [Date.UTC(2023, 0, 31), Date.UTC(2023, 1, 15), Date.UTC(2023, 1, 28)]],
])(
  'end-anchored %s frequency lines up by calendar position',
  (freq, [earlier, earlierMid, later]) => {
    const records = [
      { __timestamp: earlier, m: 1 },
      { __timestamp: earlierMid, m: 2 },
      { __timestamp: later, m: 3 },
    ];
    const data = transformData(records, 'm', freq as string);
    const previous = data.find(s => s.key === '-1')!;
    const current = data.find(s => s.key === 'current')!;
    // the earlier period's anchor day lands on the later period's anchor day
    expect(previous.values[0].x).toEqual(later);
    expect(previous.values).toHaveLength(2);
    expect(current.values).toEqual([{ x: later, y: 3 }]);
  },
);

test.each([
  // squeezed into the last day of February
  ['AS', Date.UTC(2024, 1, 28), Date.UTC(2025, 2, 1)],
  // end-anchored: squeezed into the day before the last
  ['M', Date.UTC(2025, 0, 28), Date.UTC(2025, 1, 5)],
])(
  'frequency %s keeps both points of timestamps one millisecond apart',
  (freq, start, latest) => {
    const records = [
      { __timestamp: start, m: 1 },
      { __timestamp: start + 1, m: 2 },
      { __timestamp: latest, m: 3 },
    ];
    const { values } = transformData(records, 'm', freq).find(
      s => s.key === '-1',
    )!;
    expect(values.map(({ y }) => y)).toEqual([1, 2]);
    expect(isStrictlyIncreasing(values.map(({ x }) => x))).toBe(true);
  },
);

test('quarterly frequency shifts by three calendar months', () => {
  const records = [
    { __timestamp: Date.UTC(2023, 0, 15), m: 1 },
    { __timestamp: Date.UTC(2023, 3, 15), m: 2 },
  ];
  const [previous] = transformData(records, 'm', 'QS');
  expect(previous.values).toEqual([{ x: Date.UTC(2023, 3, 15), y: 1 }]);
});

test('daily data by week keeps the millisecond shift and only its own days', () => {
  const records = [
    { __timestamp: mon1, m: 1 },
    { __timestamp: tue1, m: 2 },
    { __timestamp: mon2, m: 3 },
  ];
  const [previous, current] = transformData(records, 'm', 'W-MON');
  expect(previous.values).toEqual([
    { x: mon2, y: 1 },
    { x: tue2, y: 2 },
  ]);
  expect(current.values).toEqual([{ x: mon2, y: 3 }]);
});

test('shiftByMonths with alignEnd keeps month ends and times of day on month ends', () => {
  // Jan 26-31 shift onto February 2023 (28 days)
  const xs = [26, 27, 28, 29, 30, 31].map(day =>
    shiftByMonths(Date.UTC(2023, 0, day, 12), 1, true),
  );
  expect(xs[0]).toEqual(Date.UTC(2023, 1, 26, 12));
  expect(xs[1]).toEqual(Date.UTC(2023, 1, 27, 3)); // squeezed into Feb 27
  expect(xs[5]).toEqual(Date.UTC(2023, 1, 28, 12));
  expect(xs[4]).toBeLessThan(Date.UTC(2023, 1, 28));
  expect(isStrictlyIncreasing(xs)).toBe(true);
});

test('shiftByMonths with alignEnd stretches a short month onto a longer one', () => {
  // the end of February 2023 (28 days) shifts onto March (31 days)
  const xs = [
    Date.UTC(2023, 1, 26, 12),
    Date.UTC(2023, 1, 27),
    Date.UTC(2023, 1, 27, 12),
    Date.UTC(2023, 1, 28, 12),
  ].map(timestamp => shiftByMonths(timestamp, 1, true));
  expect(xs).toEqual([
    Date.UTC(2023, 2, 26, 12),
    Date.UTC(2023, 2, 27),
    Date.UTC(2023, 2, 29), // halfway from Mar 27 to Mar 31
    Date.UTC(2023, 2, 31, 12),
  ]);
});

const dailyRecords = (from: number, to: number) =>
  Array.from({ length: (to - from) / DAY + 1 }, (_, i) => ({
    __timestamp: from + i * DAY,
    m: i,
  }));

// M starts a new period on each month's last day, so its rows stop on Feb 27
// and the 30th only belongs to the same period in 31 day months
test.each([
  ['MS', Date.UTC(2025, 1, 28), [28, 29, 30]],
  ['M', Date.UTC(2025, 1, 27), [28, 29]],
])(
  'daily data by %s lines up month-end days of 30 and 31 day months on February',
  (freq, to, days) => {
    const from = Date.UTC(2024, 8, 1); // September
    const data = transformData(dailyRecords(from, to), 'm', freq);
    // m counts the days since September 1, so it identifies the source date
    const xsByDay = new Map<number, number[]>();
    data.forEach(({ values }) => {
      expect(isStrictlyIncreasing(values.map(({ x }) => x))).toBe(true);
      values.forEach(({ x, y }) => {
        const source = new Date(from + y! * DAY);
        if (source.getUTCMonth() !== 1) {
          const day = source.getUTCDate();
          xsByDay.set(day, [...(xsByDay.get(day) ?? []), x]);
        }
      });
    });
    days.forEach(day => {
      const xs = xsByDay.get(day)!;
      expect(xs).toHaveLength(5); // September to January
      expect(new Set(xs).size).toBe(1);
    });
  },
);

test.each(['A', 'Y'])(
  'yearly frequency %s keeps February days in place across leap years',
  freq => {
    const xsOf = (sourceYear: number, targetYear: number) => {
      const records = [
        { __timestamp: Date.UTC(sourceYear - 1, 11, 31), m: 1 },
        { __timestamp: Date.UTC(sourceYear, 1, 27), m: 2 },
        { __timestamp: Date.UTC(sourceYear, 1, 28), m: 3 },
        { __timestamp: Date.UTC(targetYear, 1, 28), m: 4 },
      ];
      return transformData(records, 'm', freq)
        .find(s => s.key === '-1')!
        .values.map(({ x }) => x);
    };
    const expected = (year: number) => [
      Date.UTC(year - 1, 11, 31),
      Date.UTC(year, 1, 27),
      Date.UTC(year, 1, 28),
    ];
    expect(xsOf(2023, 2024)).toEqual(expected(2024)); // onto a leap year
    expect(xsOf(2024, 2025)).toEqual(expected(2025)); // onto a common year
  },
);

test('sorts each line by x and drops a period with only nulls', () => {
  const records = [
    { __timestamp: Date.UTC(2024, 3, 1), m: 3 },
    { __timestamp: Date.UTC(2024, 1, 1), m: 2 },
    { __timestamp: Date.UTC(2023, 1, 1), m: null },
    { __timestamp: Date.UTC(2022, 1, 1), m: 1 },
  ];
  const data = transformData(records, 'm', 'AS');
  expect(data.map(s => s.key)).toEqual(['-2', 'current']);
  const current = data.find(s => s.key === 'current')!;
  expect(current.values.map(({ x }) => x)).toEqual([
    Date.UTC(2024, 1, 1),
    Date.UTC(2024, 3, 1),
  ]);
});
