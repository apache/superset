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

import * as d3 from 'd3';
import transformData from '../src/transformData';
import CalHeatMapImport from '../src/vendor/cal-heatmap';
import withTimeZone from './withTimeZone';

type DateFormatter = (date: Date, format: string) => string;
type FunctionalDateFormat = (date: Date) => string;

interface CalHeatMapInstance {
  options: {
    dateFormatter: DateFormatter | null;
    timeFormatter: (t: number) => string;
    valueFormatter: (v: number) => string;
    domain: string;
    subDomain: string;
    weekStartOnMonday: boolean;
    afterLoadData: (data: Record<string, number>) => Record<string, number>;
    highlightRange: [number, number] | null;
    highlight: Date[];
    rowLimit: number;
    colLimit: number;
    domainDynamicDimension: boolean;
    range: number;
    animationDuration: number;
  };
  formatDate(date: Date, format: string | FunctionalDateFormat): string;
  tip: { html(): (d: { t: number; v: number }) => string };
  legendTip: { html(): (d: number) => string };
  positionSubDomainX(d: { t: number; i: number }): number;
  getSubDomain(date: Date): Date[];
  positionSubDomainY(d: { t: number; i: number }): number;
  getSubDomainColumnNumber(date: Date): number;
  getDomain(date: Date | number, range?: Date | number): Date[];
  getMinuteDomain(date: Date, range: Date | number): Date[];
  getHighlightClassName(date: Date | number): string;
  setHighlightRange(range: [number, number] | null): void;
  dateIsEqual(a: Date | number, b: Date | number): boolean;
  dateIsLessThan(a: Date | number, b: Date | number): boolean;
  jumpDate(date: Date, count: number, step: string): Date;
  getDayOfYear(date: Date): string;
  getWeekNumber(date: Date): string;
  getWeekDay(date: Date): number;
  getDayCountInMonth(date: Date | number): number;
  getDayCountInYear(date: Date | number): number;
  getEndOfMonth(date: Date | number): Date;
  fill(): void;
  root: {
    selectAll(selector: string): {
      each(callback: (this: Element, datum: { t: number }) => void): void;
    };
  };
  _domains: {
    set(key: number, value: { t: number; i: number; v: number | null }[]): void;
  };
  _domainType: Record<string, { extractUnit(date: Date): number }>;
}

const CalHeatMap = CalHeatMapImport as unknown as new () => CalHeatMapInstance;

test('CalHeatMap delegates string date formats to the configured formatter', () => {
  const calendar = new CalHeatMap();
  const date = new Date(Date.UTC(2024, 0, 1));
  const dateFormatter = jest.fn<string, [Date, string]>(() => 'Январь');
  calendar.options.dateFormatter = dateFormatter;

  expect(calendar.formatDate(date, '%B')).toBe('Январь');
  expect(dateFormatter).toHaveBeenCalledWith(date, '%B');
});

test('CalHeatMap preserves functional formatters over the configured formatter', () => {
  const calendar = new CalHeatMap();
  const date = new Date(Date.UTC(2024, 0, 1));
  const dateFormatter = jest.fn<string, [Date, string]>(() => 'localized');
  const functionalFormat = jest.fn<string, [Date]>(() => 'custom');
  calendar.options.dateFormatter = dateFormatter;

  expect(calendar.formatDate(date, functionalFormat)).toBe('custom');
  expect(functionalFormat).toHaveBeenCalledWith(date);
  expect(dateFormatter).not.toHaveBeenCalled();
});

test('CalHeatMap keeps the D3 formatter fallback', () => {
  const calendar = new CalHeatMap();
  const date = new Date(Date.UTC(2024, 0, 1));

  expect(calendar.formatDate(date, '%B')).toBe('January');
});

test.each([
  ['spring forward', Date.UTC(2024, 2, 10), 2],
  ['fall back', Date.UTC(2024, 10, 3), 1],
] as const)('keeps all 24 UTC hours during %s', (_, start, hour) => {
  const calendar = new CalHeatMap();
  calendar.options.domain = 'day';
  calendar.options.subDomain = 'hour';

  const hours = calendar
    .getSubDomain(new Date(start))
    .map(date => date.getTime());
  const millisecondsPerHour = 3_600_000;
  expect(hours).toHaveLength(24);
  expect(hours.slice(hour, hour + 2)).toEqual([
    start + hour * millisecondsPerHour,
    start + (hour + 1) * millisecondsPerHour,
  ]);
});

test('cell tooltip HTML escapes creator-controlled formatter output', () => {
  // Regression test: the tip's .html() callback is assigned to the
  // tooltip node via innerHTML (d3-tip), so formatter output must be
  // escaped before it's returned.
  const calendar = new CalHeatMap();
  calendar.options.timeFormatter = () => '<img src=x onerror=alert(1)>';
  calendar.options.valueFormatter = () => '<svg onload=alert(2)>';

  const html = calendar.tip.html()({ t: 0, v: 1 });

  expect(html).not.toContain('<img');
  expect(html).not.toContain('<svg');
  expect(html).toContain('&lt;img');
  expect(html).toContain('&lt;svg');
});

test('legend tooltip HTML escapes creator-controlled formatter output', () => {
  const calendar = new CalHeatMap();
  calendar.options.valueFormatter = () => '<img src=x onerror=alert(1)>';

  const html = calendar.legendTip.html()(1);

  expect(html).not.toContain('<img');
  expect(html).toContain('&lt;img');
});

function positionsForMonthBlock(
  calendar: CalHeatMapInstance,
  monthStart: Date,
): number[] {
  // Mirrors how _init()/loadNewDomains() build a block's subdomain
  // list: each cell's render position is derived from its index within
  // that specific block's own cell list, not from the cell's own date.
  return calendar
    .getSubDomain(monthStart)
    .map((date, i) => calendar.positionSubDomainX({ t: date.getTime(), i }));
}

test('Month/Week domain gives every cell in a block a distinct, non-negative position', () => {
  // Regression test: a month block also renders the tail (or head) of
  // an adjacent month's week. Positioning must be relative to the
  // block being drawn, not to the cell date's own calendar month, or a
  // borrowed cell collides with one of the block's own cells and hides
  // its value.
  const calendar = new CalHeatMap();
  calendar.options.domain = 'month';
  calendar.options.subDomain = 'week';
  calendar.options.weekStartOnMonday = true;

  // May 2026 borrows 2026-04-27 as its first cell; May's own last week
  // (2026-05-25) must not resolve to the same on-screen column.
  const mayPositions = positionsForMonthBlock(
    calendar,
    new Date(Date.UTC(2026, 4, 1)),
  );
  expect(new Set(mayPositions).size).toBe(mayPositions.length);

  // June 2026's 1st falls on a Monday (the week-start day), so the
  // block has no borrowed cell. Its own first week must stay within
  // the block instead of resolving to a negative position.
  const junePositions = positionsForMonthBlock(
    calendar,
    new Date(Date.UTC(2026, 5, 1)),
  );
  expect(Math.min(...junePositions)).toBeGreaterThanOrEqual(0);
});

test.each([
  [
    'Australia/Sydney',
    Date.UTC(2023, 9, 1),
    Date.UTC(2024, 0, 1),
    [Date.UTC(2023, 9, 1), Date.UTC(2023, 10, 1), Date.UTC(2023, 11, 1)],
  ],
  [
    'America/Santiago',
    Date.UTC(2024, 8, 1),
    Date.UTC(2024, 9, 1),
    [Date.UTC(2024, 8, 1)],
  ],
] as const)(
  'draws each UTC day within the selected months across a DST transition in %s',
  (timeZone, from, to, expectedMonths) => {
    withTimeZone(timeZone, () => {
      const dayMs = 86_400_000;
      const timestamps = Array.from(
        { length: (to - from) / dayMs },
        (_, i) => from + i * dayMs,
      );
      const records = timestamps.map((__timestamp, i) => ({
        __timestamp,
        count: i + 1,
      }));
      const { data, range, start } = transformData(
        records,
        ['count'],
        from,
        to,
        'month',
        'day',
      );
      const calendar = new CalHeatMap();
      calendar.options.domain = 'month';
      calendar.options.subDomain = 'day';
      calendar.options.range = range;
      const months = calendar.getDomain(start);
      const cells = months.flatMap(month => calendar.getSubDomain(month));
      const placed = calendar.options.afterLoadData(
        data.count as Record<string, number>,
      );

      expect(months.map(month => month.getTime())).toEqual(expectedMonths);
      expect(cells.map(cell => cell.getTime())).toEqual(timestamps);
      expect(cells.map(cell => placed[cell.getTime() / 1000])).toEqual(
        records.map(record => record.count),
      );
    });
  },
);

test('keeps UTC data keys and values unchanged across DST transitions', () => {
  const calendar = new CalHeatMap();
  const data = {
    [Date.parse('2024-03-10T06:00:00Z') / 1000]: 2,
    [Date.parse('2024-03-10T07:00:00Z') / 1000]: 3,
    [Date.parse('2024-11-03T05:00:00Z') / 1000]: 5,
    [Date.parse('2024-11-03T06:00:00Z') / 1000]: 7,
  };

  expect(calendar.options.afterLoadData(data)).toEqual(data);
});

test('formats UTC dates at a boundary in the previous local year', () => {
  const calendar = new CalHeatMap();
  const date = new Date('2024-01-01T00:05:00Z');

  expect(calendar.formatDate(date, '%Y-%m-%d %H:%M')).toBe('2024-01-01 00:05');
  expect(calendar.getDayOfYear(date)).toBe('001');
  calendar.options.weekStartOnMonday = true;
  const sunday = new Date('2024-01-07T00:05:00Z');
  expect(calendar.getWeekNumber(sunday)).toBe('00');
  calendar.options.weekStartOnMonday = false;
  expect(calendar.getWeekNumber(sunday)).toBe('01');
});

test.each([
  ['min', '2024-01-01T00:05:00Z'],
  ['hour', '2024-01-01T00:00:00Z'],
  ['day', '2024-01-01T00:00:00Z'],
  ['week', '2024-01-01T00:00:00Z'],
  ['month', '2024-01-01T00:00:00Z'],
  ['year', '2024-01-01T00:00:00Z'],
] as const)('extracts the UTC %s containing a date', (unit, expected) => {
  const calendar = new CalHeatMap();
  calendar.options.weekStartOnMonday = true;
  const date = new Date('2024-01-01T00:05:36.789Z');

  expect(calendar._domainType[unit].extractUnit(date)).toBe(
    Date.parse(expected),
  );
  expect(calendar._domainType[`x_${unit}`].extractUnit(date)).toBe(
    Date.parse(expected),
  );
});

test.each([
  [true, '2024-03-04T00:00:00Z'],
  [false, '2024-03-10T00:00:00Z'],
] as const)(
  'extracts a Sunday week cell with Monday start = %s',
  (monday, expected) => {
    const calendar = new CalHeatMap();
    calendar.options.weekStartOnMonday = monday;

    expect(
      calendar._domainType.week.extractUnit(new Date('2024-03-10T02:00:00Z')),
    ).toBe(Date.parse(expected));
  },
);

const comparisonCases = [
  [
    'min',
    '2024-01-01T00:05:01Z',
    '2024-01-01T00:05:59Z',
    '2024-01-01T00:06:00Z',
  ],
  [
    'hour',
    '2024-11-03T05:01:00Z',
    '2024-11-03T05:59:00Z',
    '2024-11-03T06:00:00Z',
  ],
  [
    'day',
    '2024-01-01T00:01:00Z',
    '2024-01-01T23:59:00Z',
    '2024-01-02T00:00:00Z',
  ],
  [
    'month',
    '2024-01-01T00:00:00Z',
    '2024-01-31T23:59:00Z',
    '2024-02-01T00:00:00Z',
  ],
];

test.each([
  ...comparisonCases,
  [
    'week',
    '2024-01-01T00:00:00Z',
    '2024-01-07T23:59:00Z',
    '2024-01-08T00:00:00Z',
  ],
] as const)(
  'compares equality using UTC %s cells, including transposed cells',
  (unit, first, same, next) => {
    const calendar = new CalHeatMap();
    calendar.options.weekStartOnMonday = true;
    for (const subDomain of [unit, `x_${unit}`]) {
      calendar.options.subDomain = subDomain;
      expect(calendar.dateIsEqual(new Date(first), new Date(same))).toBe(true);
      expect(calendar.dateIsEqual(Date.parse(first), Date.parse(next))).toBe(
        false,
      );
      expect(
        calendar.dateIsEqual(
          Date.parse(first),
          Date.parse('2025-01-01T00:00:00Z'),
        ),
      ).toBe(false);
    }
  },
);

test.each(comparisonCases)(
  'orders UTC %s cells after removing smaller units',
  (unit, first, same, next) => {
    const calendar = new CalHeatMap();
    for (const subDomain of [unit, `x_${unit}`]) {
      calendar.options.subDomain = subDomain;
      expect(calendar.dateIsLessThan(new Date(first), new Date(same))).toBe(
        false,
      );
      expect(calendar.dateIsLessThan(Date.parse(first), Date.parse(next))).toBe(
        true,
      );
      expect(calendar.dateIsLessThan(Date.parse(next), Date.parse(first))).toBe(
        false,
      );
    }
  },
);

test.each([
  ['hour', '2024-03-10T06:30:00Z', '2024-03-10T07:30:00Z'],
  ['day', '2024-03-10T00:00:00Z', '2024-03-11T00:00:00Z'],
  ['week', '2024-03-04T00:00:00Z', '2024-03-11T00:00:00Z'],
  ['month', '2024-03-01T00:00:00Z', '2024-04-01T00:00:00Z'],
  ['year', '2024-01-01T00:00:00Z', '2025-01-01T00:00:00Z'],
] as const)(
  'jumps forward and backward by UTC %s without changing the input',
  (unit, start, end) => {
    const calendar = new CalHeatMap();
    const date = new Date(start);

    expect(calendar.jumpDate(date, 1, unit)).toEqual(new Date(end));
    expect(calendar.jumpDate(new Date(end), -1, unit)).toEqual(date);
    expect(date.toISOString()).toBe(start.replace('Z', '.000Z'));
  },
);

test.each([
  [
    'hour',
    '2024-03-10T06:30:00Z',
    '2024-03-10T06:00:00Z',
    '2024-03-10T07:00:00Z',
    '2024-03-10T08:30:00Z',
  ],
  [
    'day',
    '2024-03-10T00:30:00Z',
    '2024-03-10T00:00:00Z',
    '2024-03-11T00:00:00Z',
    '2024-03-12T00:30:00Z',
  ],
  [
    'week',
    '2024-03-06T00:30:00Z',
    '2024-03-04T00:00:00Z',
    '2024-03-11T00:00:00Z',
    '2024-03-18T00:00:00Z',
  ],
  [
    'month',
    '2024-03-01T00:30:00Z',
    '2024-03-01T00:00:00Z',
    '2024-04-01T00:00:00Z',
    '2024-05-01T00:30:00Z',
  ],
  [
    'year',
    '2024-01-01T00:30:00Z',
    '2024-01-01T00:00:00Z',
    '2025-01-01T00:00:00Z',
    '2026-01-01T00:30:00Z',
  ],
] as const)(
  'generates UTC %s domains for counts and date bounds in both directions',
  (domain, input, first, second, end) => {
    const calendar = new CalHeatMap();
    calendar.options.domain = domain;
    calendar.options.weekStartOnMonday = true;
    calendar.options.range = 2;
    const expected = [new Date(first), new Date(second)];

    expect(calendar.getDomain(Date.parse(input))).toEqual(expected);
    expect(calendar.getDomain(new Date(input), new Date(end))).toEqual(
      expected,
    );
    expect(calendar.getDomain(new Date(end), new Date(first))).toEqual(
      expected,
    );
    expect(calendar.getDomain(new Date(end), -2)).toEqual(expected);
  },
);

test('generates UTC minute ranges with numeric and date bounds', () => {
  const calendar = new CalHeatMap();
  const start = new Date('2024-01-01T00:05:00Z');
  const expected = [
    new Date('2024-01-01T00:00:00Z'),
    new Date('2024-01-01T00:01:00Z'),
  ];

  expect(calendar.getMinuteDomain(start, 2)).toEqual(expected);
  const hour = calendar.getMinuteDomain(
    start,
    new Date('2024-01-01T01:05:00Z'),
  );
  expect(hour).toHaveLength(60);
  expect(hour[0]).toEqual(expected[0]);
  expect(hour[59]).toEqual(new Date('2024-01-01T00:59:00Z'));
});

test.each([
  [true, '2024-03-04T00:30:00Z', '2024-03-04T00:00:00Z'],
  [true, '2024-03-10T00:30:00Z', '2024-03-04T00:00:00Z'],
  [true, '2024-03-06T00:30:00Z', '2024-03-04T00:00:00Z'],
  [false, '2024-03-10T00:30:00Z', '2024-03-10T00:00:00Z'],
] as const)(
  'generates UTC weeks for Monday start = %s from %s',
  (monday, input, expected) => {
    const calendar = new CalHeatMap();
    calendar.options.domain = 'week';
    calendar.options.weekStartOnMonday = monday;

    expect(calendar.getDomain(new Date(input), 1)).toEqual([
      new Date(expected),
    ]);
  },
);

test('computes UTC month lengths, leap years and weekdays', () => {
  const calendar = new CalHeatMap();
  const leapYear = new Date('2024-01-01T00:30:00Z');
  const february = new Date('2024-02-01T00:30:00Z');
  expect(calendar.getDayCountInYear(leapYear)).toBe(366);
  expect(calendar.getDayCountInYear(Date.parse('2025-01-01T00:30:00Z'))).toBe(
    365,
  );
  expect(calendar.getDayCountInMonth(february)).toBe(29);
  expect(calendar.getEndOfMonth(february.getTime())).toEqual(
    new Date('2024-02-29T00:00:00Z'),
  );
  calendar.options.weekStartOnMonday = true;
  expect(calendar.getWeekDay(new Date('2024-03-10T00:30:00Z'))).toBe(6);
  expect(calendar.getWeekDay(leapYear)).toBe(0);
  calendar.options.weekStartOnMonday = false;
  expect(calendar.getWeekDay(new Date('2024-03-10T00:30:00Z'))).toBe(0);
});

// Coordinates use 10px cells with 2px padding. Near UTC midnight these
// timestamps belong to another date in the test's local timezone.
test.each([
  ['hour', 'min', 0, '2024-01-01T00:35:00Z', 3, 5],
  ['day', 'hour', 0, '2024-01-01T00:30:00Z', 0, 0],
  ['month', 'hour', 0, '2024-03-02T00:30:00Z', 4, 0],
  ['month', 'hour', 5, '2024-03-02T00:30:00Z', 4, 4],
  ['week', 'hour', 0, '2024-03-05T00:30:00Z', 4, 0],
  ['week', 'hour', 5, '2024-03-05T00:30:00Z', 4, 4],
  ['month', 'day', 0, '2024-03-02T00:30:00Z', 0, 5],
  ['month', 'day', 5, '2024-03-02T00:30:00Z', 0, 1],
  ['year', 'month', 0, '2024-03-01T00:30:00Z', 2, 0],
] as const)(
  'positions %s/%s UTC cells with row limit %s',
  (domain, subDomain, rowLimit, input, x, y) => {
    const calendar = new CalHeatMap();
    Object.assign(calendar.options, {
      domain,
      subDomain,
      rowLimit,
      weekStartOnMonday: true,
    });
    const datum = { t: Date.parse(input), i: 0 };
    expect(calendar.positionSubDomainX(datum)).toBe(x * 12);
    expect(calendar.positionSubDomainY(datum)).toBe(y * 12);
  },
);

test.each([
  ['month', 'day', '2024-03-01T00:00:00Z', 5],
  ['year', 'day', '2024-01-01T00:00:00Z', 53],
  ['month', 'week', '2024-03-01T00:00:00Z', 5],
] as const)(
  'sizes dynamic %s/%s grids using UTC boundaries',
  (domain, subDomain, input, columns) => {
    const calendar = new CalHeatMap();
    Object.assign(calendar.options, {
      domain,
      subDomain,
      domainDynamicDimension: true,
      weekStartOnMonday: true,
    });
    expect(calendar.getSubDomainColumnNumber(new Date(input))).toBe(columns);
  },
);

test.each([
  [true, 2024, 53, '2024-01-01', '2024-12-30'],
  [false, 2023, 53, '2023-01-01', '2023-12-31'],
  [true, 2025, 53, '2024-12-30', '2025-12-29'],
  [false, 2024, 53, '2023-12-31', '2024-12-29'],
  [true, 2012, 54, '2011-12-26', '2012-12-31'],
] as const)(
  'includes the final week with Monday start = %s in %s',
  (monday, year, count, first, last) => {
    const calendar = new CalHeatMap();
    Object.assign(calendar.options, {
      domain: 'year',
      subDomain: 'week',
      weekStartOnMonday: monday,
    });
    const cells = calendar.getSubDomain(new Date(Date.UTC(year, 0)));
    expect(cells).toHaveLength(count);
    expect(cells[0]).toEqual(new Date(`${first}T00:00:00Z`));
    expect(cells[count - 1]).toEqual(new Date(`${last}T00:00:00Z`));
  },
);

test.each([1, 3])(
  'positions year/week cells in order with %i row(s)',
  rowLimit => {
    const calendar = new CalHeatMap();
    Object.assign(calendar.options, {
      domain: 'year',
      subDomain: 'week',
      weekStartOnMonday: true,
      rowLimit,
    });
    const cells = calendar.getSubDomain(new Date(Date.UTC(2025, 0)));
    const positions = cells.map((date, i) => {
      const cell = { t: date.getTime(), i };
      return [
        calendar.positionSubDomainX(cell),
        calendar.positionSubDomainY(cell),
      ];
    });
    expect(positions[0]).toEqual([0, 0]);
    expect(new Set(positions.map(position => position.join(','))).size).toBe(
      cells.length,
    );
  },
);

test('range highlighting includes the start, excludes the end and overrides explicit dates', () => {
  const calendar = new CalHeatMap();
  const start = Date.parse('2024-01-01T00:00:00Z');
  const end = Date.parse('2024-01-03T00:00:00Z');
  calendar.options.subDomain = 'day';
  calendar.options.highlight = [new Date(end)];
  calendar.options.highlightRange = [start, end];

  expect(calendar.getHighlightClassName(start - 1)).toBe('');
  expect(calendar.getHighlightClassName(start)).toBe(' highlight');
  expect(calendar.getHighlightClassName(new Date(end - 1))).toBe(' highlight');
  expect(calendar.getHighlightClassName(end)).toBe('');
  calendar.options.highlightRange = null;
  expect(calendar.getHighlightClassName(end)).toBe(' highlight');
  expect(calendar.getHighlightClassName(start)).toBe('');
});

test('uses the current UTC cell class only inside the selected range', () => {
  jest.useFakeTimers().setSystemTime(new Date('2024-01-01T00:30:00Z'));
  try {
    const calendar = new CalHeatMap();
    calendar.options.subDomain = 'day';
    const start = Date.parse('2024-01-01T00:00:00Z');
    calendar.options.highlightRange = [start, start + 86_400_000];
    expect(calendar.getHighlightClassName(start)).toBe(' highlight-now');
    calendar.options.highlightRange = [start - 86_400_000, start];
    expect(calendar.getHighlightClassName(start)).toBe('');
  } finally {
    jest.useRealTimers();
  }
});

test('updates rectangle and text selection classes immediately without changing cell values', () => {
  jest.useFakeTimers().setSystemTime(new Date('2024-01-02T00:30:00Z'));
  const container = document.createElement('div');
  document.body.appendChild(container);
  try {
    const calendar = new CalHeatMap();
    calendar.options.subDomain = 'day';
    calendar.options.animationDuration = 100;
    const start = Date.parse('2024-01-01T00:00:00Z');
    const day = 86_400_000;
    const cells = [0, 1, 2].map(i => ({ t: start + i * day, i, v: null }));
    calendar._domains.set(start, cells);
    const root = d3.select(container).append('svg');
    calendar.root = root;
    const groups = root
      .append('svg')
      .attr('class', 'graph-domain')
      .append('svg')
      .attr('class', 'graph-subdomain-group')
      .datum(start)
      .selectAll('g')
      .data(cells)
      .enter()
      .append('g');
    groups.append('rect').attr('class', 'graph-rect').attr('fill', 'red');
    groups.append('text').attr('class', 'subdomain-text').text('value');
    const rects = Array.from(container.querySelectorAll('rect'));
    const texts = Array.from(container.querySelectorAll('text'));
    const expectSelection = (selected: number[], current: number[]) => {
      for (const elements of [rects, texts]) {
        elements.forEach((element, index) => {
          expect(element.classList.contains('highlight')).toBe(
            selected.includes(index),
          );
          expect(element.classList.contains('highlight-now')).toBe(
            current.includes(index),
          );
        });
      }
    };

    calendar.setHighlightRange([start, start + 2 * day]);
    expect(calendar.options.highlightRange).toEqual([start, start + 2 * day]);
    expectSelection([0], [1]);
    calendar.fill();
    // Selection classes must be written before the pending value transition.
    expectSelection([0], [1]);
    calendar.setHighlightRange([start + 2 * day, start + 3 * day]);
    expectSelection([2], []);
    jest.advanceTimersByTime(200);
    expectSelection([2], []);
    expect(rects.every(rect => rect.classList.contains('graph-rect'))).toBe(
      true,
    );
    expect(rects.every(rect => rect.getAttribute('fill') === 'red')).toBe(true);
    expect(texts.map(text => text.textContent)).toEqual([
      'value',
      'value',
      'value',
    ]);
    expect(cells.map(cell => cell.v)).toEqual([null, null, null]);
    calendar.setHighlightRange(null);
    expect(calendar.options.highlightRange).toBeNull();
    expectSelection([], []);
  } finally {
    container.remove();
    jest.useRealTimers();
  }
});
