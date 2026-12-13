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

import CalHeatMapImport from '../src/vendor/cal-heatmap';
import transformData from '../src/transformData';
import { convertUTCTimestampToLocal } from '../src/utils';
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
    range: number;
    afterLoadData(timestamps: Record<string, number>): Record<number, number>;
  };
  formatDate(date: Date, format: string | FunctionalDateFormat): string;
  tip: { html(): (d: { t: number; v: number }) => string };
  legendTip: { html(): (d: number) => string };
  positionSubDomainX(d: { t: number; i: number }): number;
  getSubDomain(date: Date): Date[];
  getDomain(date: Date | number): Date[];
}

const CalHeatMap = CalHeatMapImport as unknown as new () => CalHeatMapInstance;

test('CalHeatMap delegates string date formats to the configured formatter', () => {
  const calendar = new CalHeatMap();
  const date = new Date(2024, 0, 1);
  const dateFormatter = jest.fn<string, [Date, string]>(() => 'Январь');
  calendar.options.dateFormatter = dateFormatter;

  expect(calendar.formatDate(date, '%B')).toBe('Январь');
  expect(dateFormatter).toHaveBeenCalledWith(date, '%B');
});

test('CalHeatMap preserves functional formatters over the configured formatter', () => {
  const calendar = new CalHeatMap();
  const date = new Date(2024, 0, 1);
  const dateFormatter = jest.fn<string, [Date, string]>(() => 'localized');
  const functionalFormat = jest.fn<string, [Date]>(() => 'custom');
  calendar.options.dateFormatter = dateFormatter;

  expect(calendar.formatDate(date, functionalFormat)).toBe('custom');
  expect(functionalFormat).toHaveBeenCalledWith(date);
  expect(dateFormatter).not.toHaveBeenCalled();
});

test('CalHeatMap keeps the D3 formatter fallback', () => {
  const calendar = new CalHeatMap();
  const date = new Date(2024, 0, 1);

  expect(calendar.formatDate(date, '%B')).toBe('January');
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
  const mayPositions = positionsForMonthBlock(calendar, new Date(2026, 4, 1));
  expect(new Set(mayPositions).size).toBe(mayPositions.length);

  // June 2026's 1st falls on a Monday (the week-start day), so the
  // block has no borrowed cell. Its own first week must stay within
  // the block instead of resolving to a negative position.
  const junePositions = positionsForMonthBlock(calendar, new Date(2026, 5, 1));
  expect(Math.min(...junePositions)).toBeGreaterThanOrEqual(0);
});

test('month domain draws every month of a range starting on a DST-start day', () => {
  withTimeZone('Australia/Sydney', () => {
    const from = Date.UTC(2023, 9, 1);
    const { range } = transformData(
      [],
      ['m'],
      from,
      Date.UTC(2024, 0, 1),
      'month',
      'day',
    );
    const calendar = new CalHeatMap();
    calendar.options.domain = 'month';
    calendar.options.range = range;
    // Mirrors Calendar.ts, which anchors cal-heatmap at the converted start.
    const months = calendar.getDomain(convertUTCTimestampToLocal(from));

    expect(range).toBe(3);
    expect(months.map(date => [date.getFullYear(), date.getMonth()])).toEqual([
      [2023, 9],
      [2023, 10],
      [2023, 11],
    ]);
  });
});

// One data point per UTC day in [from, to), keyed by unix seconds like the
// chart payload, with the value equal to the day's ordinal.
function dailyPoints(from: number, to: number) {
  const points: Record<string, number> = {};
  for (let ms = from, i = 1; ms < to; ms += 24 * 60 * 60 * 1000, i += 1) {
    points[String(ms / 1000)] = i;
  }
  return points;
}

test('afterLoadData places every daily point of a DST-start month range in a drawn block', () => {
  withTimeZone('Australia/Sydney', () => {
    const from = Date.UTC(2023, 9, 1);
    const to = Date.UTC(2024, 0, 1);
    const points = dailyPoints(from, to);
    const { range } = transformData([], ['m'], from, to, 'month', 'day');
    const calendar = new CalHeatMap();
    calendar.options.domain = 'month';
    calendar.options.range = range;
    const blocks = calendar.getDomain(convertUTCTimestampToLocal(from));
    const drawn = new Set(blocks.map(d => d.getFullYear() * 12 + d.getMonth()));

    const placed = calendar.options.afterLoadData(points);
    const keys = Object.keys(placed).map(Number);

    expect(keys).toHaveLength(Object.keys(points).length);
    expect(
      keys.every(key => {
        const date = new Date(key * 1000);
        return drawn.has(date.getFullYear() * 12 + date.getMonth());
      }),
    ).toBe(true);
    // 2023-10-01 is the local DST-start day: its point sits on local midnight.
    expect(placed[new Date(2023, 9, 1).getTime() / 1000]).toBe(1);
  });
});

test('afterLoadData keeps one point per day across a skipped local midnight', () => {
  withTimeZone('America/Santiago', () => {
    const from = Date.UTC(2024, 8, 1);
    const to = Date.UTC(2024, 8, 16);
    const points = dailyPoints(from, to);

    const placed = new CalHeatMap().options.afterLoadData(points);
    const days = Object.keys(placed).map(key => {
      const date = new Date(Number(key) * 1000);
      return [date.getFullYear(), date.getMonth(), date.getDate()].join('-');
    });

    expect(days).toEqual(
      Array.from({ length: 15 }, (_, i) => `2024-8-${i + 1}`),
    );
  });
});

test('afterLoadData keeps hourly points on their UTC hour across a fall-back day', () => {
  withTimeZone('America/New_York', () => {
    const points: Record<string, number> = {};
    for (let hour = 0; hour < 24; hour += 1) {
      points[String(Date.UTC(2024, 10, 3, hour) / 1000)] = 1;
    }

    const placed = new CalHeatMap().options.afterLoadData(points);
    const hours = Object.keys(placed).map(key =>
      new Date(Number(key) * 1000).getHours(),
    );

    expect(hours).toEqual(Array.from({ length: 24 }, (_, hour) => hour));
  });
});
