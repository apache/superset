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
import '@testing-library/jest-dom';
import { render } from '@testing-library/react';
import { supersetTheme, ThemeProvider } from '@apache-superset/core/theme';
import {
  ChartProps,
  SMART_DATE_ID,
  type QueryFormData,
} from '@superset-ui/core';
import PivotTableChart from '../src/PivotTableChart';
import transformProps from '../src/plugin/transformProps';
import buildGroupbyCombinations, {
  groupingMarkerLabel,
} from '../src/plugin/utilities';
import {
  MetricsLayoutEnum,
  type PivotTableProps,
  type PivotTableQueryFormData,
} from '../src/types';

type Row = Record<string, string | number | null>;

const NUMERIC = 0;
const STRING = 1;
const TEMPORAL = 2;

const LAST_ORDER = {
  expressionType: 'SIMPLE',
  aggregate: 'MAX',
  column: { column_name: 'order_date', type_generic: TEMPORAL },
  label: 'Last order',
};
const SALES = {
  expressionType: 'SQL',
  sqlExpression: 'SUM(sales)',
  label: 'Sales',
};

const at = (date: string) => Date.parse(`${date}Z`);

const ORDERS: Row[] = [
  {
    region: 'East',
    shop: 'A',
    'Last order': at('2026-11-14T15:30:00'),
    Sales: 1200,
  },
  {
    region: 'East',
    shop: 'B',
    'Last order': at('2026-11-16T09:00:00'),
    Sales: 1100,
  },
  {
    region: 'West',
    shop: 'A',
    'Last order': at('2026-11-20T18:45:10'),
    Sales: 2500,
  },
  {
    region: 'West',
    shop: 'B',
    'Last order': at('2026-11-10T00:00:00'),
    Sales: 3500,
  },
];

const BASE_FORM_DATA = {
  viz_type: 'pivot_table_v2',
  datasource: '1__table',
  groupbyRows: ['region'],
  groupbyColumns: ['shop'],
  metrics: [LAST_ORDER],
  metricsLayout: MetricsLayoutEnum.COLUMNS,
  tableRenderer: 'Table',
  colOrder: 'key_a_to_z',
  rowOrder: 'key_a_to_z',
  aggregateFunction: 'Metric',
  valueFormat: 'SMART_NUMBER',
  dateFormat: SMART_DATE_ID,
  rowTotals: true,
  colTotals: true,
};

const max = (values: (string | number | null)[]) => {
  const present = values.filter(value => value !== null);
  return present.length ? present.reduce((a, b) => (b! > a! ? b : a)) : null;
};
const sum = (values: (string | number | null)[]) =>
  values.reduce<number>((acc, value) => acc + Number(value), 0);

// Answer the chart's query the way the database does: one row per group of
// every rollup level, with GROUPING() markers.
function queryLevels(rows: Row[], formData: Record<string, unknown>): Row[] {
  const levels = buildGroupbyCombinations(
    formData as unknown as PivotTableQueryFormData,
  ).map(({ rows: r, columns: c }) => [...r, ...c] as string[]);
  const dims = Array.from(new Set(levels.flat()));
  return levels.flatMap(level => {
    const groups = new Map<string, Row[]>();
    rows.forEach(row => {
      const key = level.map(dim => row[dim]).join('|');
      groups.set(key, [...(groups.get(key) ?? []), row]);
    });
    return Array.from(groups.values()).map(group => ({
      ...Object.fromEntries(
        dims.flatMap(dim => [
          [dim, level.includes(dim) ? group[0][dim] : null],
          [groupingMarkerLabel(dim), level.includes(dim) ? 0 : 1],
        ]),
      ),
      'Last order': max(group.map(row => row['Last order'])),
      Sales: sum(group.map(row => row.Sales)),
    }));
  });
}

function renderChart({
  rows = ORDERS,
  types = {},
  datasource = {},
  ...overrides
}: {
  rows?: Row[];
  types?: Record<string, number>;
  datasource?: Record<string, unknown>;
  [key: string]: unknown;
} = {}) {
  const formData = { ...BASE_FORM_DATA, ...overrides };
  const columns: Record<string, number> = {
    region: STRING,
    shop: STRING,
    'Last order': TEMPORAL,
    Sales: NUMERIC,
    ...types,
  };
  const chartProps = new ChartProps<QueryFormData>({
    formData: formData as unknown as QueryFormData,
    width: 800,
    height: 600,
    queriesData: [
      {
        data:
          formData.aggregateFunction === 'Metric'
            ? queryLevels(rows, formData)
            : rows,
        colnames: Object.keys(columns),
        coltypes: Object.values(columns),
      },
    ],
    hooks: { setDataMask: jest.fn() },
    filterState: { selectedFilters: {} },
    datasource: { verboseMap: {}, columnFormats: {}, ...datasource },
    theme: supersetTheme,
  });
  const props = transformProps(chartProps) as unknown as PivotTableProps;
  const { container } = render(
    <ThemeProvider theme={supersetTheme}>
      <PivotTableChart {...props} />
    </ThemeProvider>,
  );
  return Array.from(container.querySelectorAll('tbody tr')).map(tr =>
    Array.from((tr as HTMLTableRowElement).cells).map(
      cell => cell.textContent ?? '',
    ),
  );
}

const EAST_A = '2026-11-14 15:30:00';
const EAST_B = '2026-11-16 09:00:00';
const WEST_A = '2026-11-20 18:45:10';
const WEST_B = '2026-11-10 00:00:00';

test('shows a date metric as dates in cells, totals and the grand total', () => {
  expect(renderChart()).toEqual([
    ['East', EAST_A, EAST_B, EAST_B],
    ['West', WEST_A, WEST_B, WEST_A],
    ['Total', WEST_A, EAST_B, WEST_A],
  ]);
});

test('shows a date metric as dates when the metrics are on rows', () => {
  expect(renderChart({ metricsLayout: MetricsLayoutEnum.ROWS })).toEqual([
    ['Last order', 'East', EAST_A, EAST_B, EAST_B],
    ['West', WEST_A, WEST_B, WEST_A],
    ['Total', WEST_A, EAST_B, WEST_A],
  ]);
});

test('shows a date metric as dates when there are no column dimensions', () => {
  expect(renderChart({ groupbyColumns: [] })).toEqual([
    ['East', EAST_B, EAST_B],
    ['West', WEST_A, WEST_A],
    ['Total', WEST_A, WEST_A],
  ]);
});

test('shows the subtotals of a date metric as dates', () => {
  expect(
    renderChart({
      groupbyRows: ['region', 'shop'],
      groupbyColumns: [],
      rowSubTotals: true,
      rowTotals: false,
    }),
  ).toEqual([
    ['East', 'A', EAST_A],
    ['B', EAST_B],
    ['Subtotal', EAST_B],
    ['West', 'A', WEST_A],
    ['B', WEST_B],
    ['Subtotal', WEST_A],
    ['Total', WEST_A],
  ]);
});

test.each([false, true])(
  'keeps the number format of other metrics (combined metrics: %s)',
  combineMetric => {
    const rows = renderChart({
      metrics: [LAST_ORDER, SALES],
      groupbyColumns: [],
      currencyFormat: { symbol: 'USD', symbolPosition: 'prefix' },
      combineMetric,
    });
    expect(rows.map(row => row.slice(0, 3))).toEqual([
      ['East', EAST_B, '$ 2.3k'],
      ['West', WEST_A, '$ 6k'],
      ['Total', WEST_A, '$ 8.3k'],
    ]);
  },
);

test('uses the time grain for dimensions but not for a date metric', () => {
  const rows = ORDERS.slice(0, 1).map(row => ({
    ...row,
    region: at('2026-11-01T00:00:00'),
  }));
  expect(
    renderChart({
      rows,
      types: { region: TEMPORAL },
      groupbyColumns: [],
      timeGrainSqla: 'P1M',
      time_grain_sqla: 'P1M',
      rowTotals: false,
      colTotals: false,
    }),
  ).toEqual([['Nov 2026', EAST_A]]);
});

test('applies the chosen date format to a date metric', () => {
  expect(renderChart({ dateFormat: '%d/%m/%Y' })).toEqual([
    ['East', '14/11/2026', '16/11/2026', '16/11/2026'],
    ['West', '20/11/2026', '10/11/2026', '20/11/2026'],
    ['Total', '20/11/2026', '16/11/2026', '20/11/2026'],
  ]);
});

test.each([
  ['a time format', '%Y/%m', '2026/11'],
  ['a time format without padding', '%-d.%-m.', '16.11.'],
  ['a number format', ',.2f', '16/11/2026'],
  ['a percent number format', '.1%', '16/11/2026'],
  ['a trimmed percent number format', '.2~%', '16/11/2026'],
])(
  'uses the format saved with a date metric only when it is for dates: %s',
  (_, savedFormat, expected) => {
    const [east] = renderChart({
      groupbyColumns: [],
      dateFormat: '%d/%m/%Y',
      datasource: { columnFormats: { 'Last order': savedFormat } },
    });
    expect(east).toEqual(['East', expected, expected]);
  },
);

test('shows dates when the date format is cleared', () => {
  const [east] = renderChart({ groupbyColumns: [], dateFormat: null });
  expect(east).toEqual(['East', EAST_B, EAST_B]);
});

test('ignores a currency saved with a date metric', () => {
  const [east] = renderChart({
    groupbyColumns: [],
    currencyFormat: { symbol: 'USD', symbolPosition: 'prefix' },
    datasource: {
      currencyFormats: {
        'Last order': { symbol: 'EUR', symbolPosition: 'prefix' },
      },
    },
  });
  expect(east).toEqual(['East', EAST_B, EAST_B]);
});

test('leaves a missing date blank', () => {
  const rows = ORDERS.map(row =>
    row.region === 'East' ? { ...row, 'Last order': null } : row,
  );
  expect(renderChart({ rows })).toEqual([
    ['East', '', '', ''],
    ['West', WEST_A, WEST_B, WEST_A],
    ['Total', WEST_A, WEST_B, WEST_A],
  ]);
});

test('shows dates that arrive as text unchanged', () => {
  const rows = ORDERS.map(row => ({ ...row, 'Last order': '2026-11-14' }));
  const [east] = renderChart({ rows, groupbyColumns: [] });
  expect(east).toEqual(['East', '2026-11-14', '2026-11-14']);
});

test('keeps percentages when values are shown as a share', () => {
  const [east] = renderChart({ showValuesAs: 'percent_row' });
  expect(east.slice(1)).toEqual([
    expect.stringMatching(/^\d+\.\d%$/),
    expect.stringMatching(/^\d+\.\d%$/),
    '100.0%',
  ]);
});

test.each([
  ['Minimum', [EAST_A, WEST_B, WEST_B]],
  ['Maximum', [EAST_B, WEST_A, WEST_A]],
  // First and last in the order of the query result
  ['First', [EAST_A, WEST_A, EAST_A]],
  ['Last', [EAST_B, WEST_B, WEST_B]],
  [
    'Average',
    ['2026-11-15 12:15:00', '2026-11-15 09:22:35', '2026-11-15 10:48:47'],
  ],
  [
    'Median',
    ['2026-11-15 12:15:00', '2026-11-15 09:22:35', '2026-11-15 12:15:00'],
  ],
  ['Count', ['2', '2', '4']],
  ['Count Unique Values', ['2', '2', '4']],
  [
    'List Unique Values',
    [
      `${EAST_A}, ${EAST_B}`,
      `${WEST_A}, ${WEST_B}`,
      `${EAST_A}, ${EAST_B}, ${WEST_A}, ${WEST_B}`,
    ],
  ],
  // The sum or spread of dates is not a date, and means nothing
  ['Sum', ['', '', '']],
  ['Sample Variance', ['', '', '']],
  ['Sample Standard Deviation', ['', '', '']],
])(
  'keeps dates in cells and fits the totals to the "%s" aggregation',
  (aggregateFunction, totals) => {
    const rows = renderChart({ aggregateFunction });
    expect(rows[0].slice(1, 3)).toEqual([EAST_A, EAST_B]);
    expect(rows[1].slice(1, 3)).toEqual([WEST_A, WEST_B]);
    expect(rows.map(row => row[row.length - 1])).toEqual(totals);
  },
);

test('fits each total to its metric when dates and numbers are mixed', () => {
  const rows = renderChart({
    aggregateFunction: 'Sum',
    metrics: [LAST_ORDER, SALES],
    groupbyColumns: [],
    groupbyRows: ['region', 'shop'],
    rowSubTotals: true,
    rowTotals: false,
  });
  expect(rows).toEqual([
    ['East', 'A', EAST_A, '1.2k'],
    ['B', EAST_B, '1.1k'],
    ['Subtotal', '', '2.3k'],
    ['West', 'A', WEST_A, '2.5k'],
    ['B', WEST_B, '3.5k'],
    ['Subtotal', '', '6k'],
    ['Total', '', '8.3k'],
  ]);
});

test('leaves the totals blank when every date is missing', () => {
  const rows = ORDERS.map(row => ({ ...row, 'Last order': null }));
  ['Average', 'Median', 'Maximum', 'First'].forEach(aggregateFunction => {
    const table = renderChart({ rows, aggregateFunction });
    expect(table.flatMap(row => row.slice(1)).join('')).toBe('');
  });
});

test('sorts rows by date, not by the text of the date', () => {
  const rows = renderChart({
    dateFormat: '%d/%m/%Y',
    groupbyColumns: [],
    aggregateFunction: 'List Unique Values',
    rowOrder: 'value_z_to_a',
    groupbyRows: ['day'],
    types: { day: STRING },
    rows: [
      { day: 'x', 'Last order': at('2026-01-31T00:00:00'), Sales: 1 },
      { day: 'y', 'Last order': at('2026-12-01T00:00:00'), Sales: 1 },
    ],
    rowTotals: false,
    colTotals: false,
  });
  expect(rows).toEqual([
    ['y', '01/12/2026'],
    ['x', '31/01/2026'],
  ]);
});

test('does not take a metric named after an object property for a date', () => {
  const [east] = renderChart({
    aggregateFunction: 'Maximum',
    metrics: [{ ...SALES, label: 'constructor' }],
    rows: ORDERS.map(row => ({ ...row, constructor: row.Sales })) as Row[],
  });
  expect(east).toEqual(['East', '1.2k', '1.1k', '1.2k']);
});
