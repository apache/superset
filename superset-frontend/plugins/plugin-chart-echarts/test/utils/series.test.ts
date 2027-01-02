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
import { LegendPaddingType, SortSeriesType } from '@superset-ui/chart-controls';
import {
  AxisType,
  DataRecord,
  getNumberFormatter,
  getTimeFormatter,
  TimeGranularity,
} from '@superset-ui/core';
import { supersetTheme as theme } from '@apache-superset/core/theme';
import { GenericDataType } from '@apache-superset/core/common';
import {
  calculateLowerLogTick,
  dedupSeries,
  extractDataTotalValues,
  extractGroupbyLabel,
  extractSeries,
  extractShowValueIndexes,
  extractTooltipKeys,
  formatSeriesName,
  getAreaScaledSymbolSize,
  getAxisType,
  getChartPadding,
  getLegendProps,
  getLegendScrollDataIndex,
  getLegendTextWidthBudget,
  getTruncatedLegendTooltip,
  getOverMaxHiddenFormatter,
  getMinAndMaxFromBounds,
  capTickMarks,
  getTemporalTickValues,
  measureTextInkWidth,
  measureTextWidth,
  sanitizeHtml,
  sortAndFilterSeries,
  sortRows,
  getTimeCompareStackId,
  DERIVED_SERIES_DASH_PATTERNS,
  getDerivedSeriesDashPattern,
  getSeriesLineTypes,
  getDerivedSeriesPatternIndex,
} from '../../src/utils/series';
import {
  EchartsTimeseriesSeriesType,
  LegendOrientation,
  LegendType,
} from '../../src/types';
import { defaultLegendPadding } from '../../src/defaults';
import { NULL_STRING, StackControlsValue } from '../../src/constants';

const {
  getHorizontalLegendAvailableWidth,
  getLegendLayoutResult,
}: {
  getHorizontalLegendAvailableWidth: (args: {
    chartWidth: number;
    orientation: LegendOrientation.Top | LegendOrientation.Bottom;
    padding?: LegendPaddingType;
    zoomable?: boolean;
  }) => number;
  getLegendLayoutResult: (args: {
    availableHeight?: number;
    availableWidth?: number;
    chartHeight: number;
    chartWidth: number;
    legendItems?: (
      | string
      | number
      | null
      | undefined
      | { name?: string | number | null }
    )[];
    legendMargin?: string | number | null;
    maxLabelWidth?: number;
    orientation: LegendOrientation;
    show: boolean;
    showSelectors?: boolean;
    theme: typeof theme;
    type: LegendType;
  }) => {
    effectiveMargin?: number;
    effectiveType: LegendType;
  };
} = require('../../src/utils/series');

const {
  resolveLegendLayout,
}: {
  resolveLegendLayout: (args: {
    availableHeight?: number;
    availableWidth?: number;
    chartHeight: number;
    chartWidth: number;
    legendItems?: (
      | string
      | number
      | null
      | undefined
      | { name?: string | number | null }
    )[];
    legendMargin?: string | number | null;
    maxLabelWidth?: number;
    orientation: LegendOrientation;
    show: boolean;
    showSelectors?: boolean;
    theme: typeof theme;
    type: LegendType;
  }) => {
    effectiveLegendMargin?: string | number | null;
    effectiveLegendType: LegendType;
    legendLayout: {
      effectiveMargin?: number;
      effectiveType: LegendType;
    };
  };
} = require('../../src/utils/legendLayout');

const expectedThemeProps = {
  selector: ['all', 'inverse'],
  selected: {},
  selectorLabel: {
    fontFamily: theme.fontFamily,
    fontSize: theme.fontSizeSM,
    color: theme.colorText,
    borderColor: theme.colorBorder,
  },
};

const expectedScrollThemeProps = {
  ...expectedThemeProps,
  animation: false,
};

const sortData: DataRecord[] = [
  { my_x_axis: 'abc', x: 1, y: 0, z: 2 },
  { my_x_axis: 'foo', x: null, y: 10, z: 5 },
  { my_x_axis: null, x: 4, y: 3, z: 7 },
];

const sortDataWithNumbers: DataRecord[] = [
  {
    my_x_axis: 'my_axis',
    '9. September': 6,
    6: 1,
    '11. November': 8,
    8: 2,
    '10. October': 1,
    10: 4,
    '3. March': 2,
    '8. August': 6,
    2: 1,
    12: 3,
    9: 1,
    '1. January': 1,
    '4. April': 12,
    '2. February': 9,
    5: 4,
    3: 1,
    11: 2,
    '12. December': 4,
    1: 7,
    '6. June': 1,
    4: 5,
    7: 2,
    c: 0,
    '7. July': 2,
    d: 0,
    '5. May': 4,
    a: 1,
  },
];

const totalStackedValues = [3, 15, 14];

test('sortRows by name ascending', () => {
  expect(
    sortRows(
      sortData,
      totalStackedValues,
      'my_x_axis',
      SortSeriesType.Name,
      true,
    ),
  ).toEqual([
    { row: { my_x_axis: 'abc', x: 1, y: 0, z: 2 }, totalStackedValue: 3 },
    { row: { my_x_axis: 'foo', x: null, y: 10, z: 5 }, totalStackedValue: 15 },
    { row: { my_x_axis: null, x: 4, y: 3, z: 7 }, totalStackedValue: 14 },
  ]);
});

test('sortRows by name descending', () => {
  expect(
    sortRows(
      sortData,
      totalStackedValues,
      'my_x_axis',
      SortSeriesType.Name,
      false,
    ),
  ).toEqual([
    { row: { my_x_axis: null, x: 4, y: 3, z: 7 }, totalStackedValue: 14 },
    { row: { my_x_axis: 'foo', x: null, y: 10, z: 5 }, totalStackedValue: 15 },
    { row: { my_x_axis: 'abc', x: 1, y: 0, z: 2 }, totalStackedValue: 3 },
  ]);
});

test('sortRows by sum ascending', () => {
  expect(
    sortRows(
      sortData,
      totalStackedValues,
      'my_x_axis',
      SortSeriesType.Sum,
      true,
    ),
  ).toEqual([
    { row: { my_x_axis: 'abc', x: 1, y: 0, z: 2 }, totalStackedValue: 3 },
    { row: { my_x_axis: null, x: 4, y: 3, z: 7 }, totalStackedValue: 14 },
    { row: { my_x_axis: 'foo', x: null, y: 10, z: 5 }, totalStackedValue: 15 },
  ]);
});

test('sortRows by sum descending', () => {
  expect(
    sortRows(
      sortData,
      totalStackedValues,
      'my_x_axis',
      SortSeriesType.Sum,
      false,
    ),
  ).toEqual([
    { row: { my_x_axis: 'foo', x: null, y: 10, z: 5 }, totalStackedValue: 15 },
    { row: { my_x_axis: null, x: 4, y: 3, z: 7 }, totalStackedValue: 14 },
    { row: { my_x_axis: 'abc', x: 1, y: 0, z: 2 }, totalStackedValue: 3 },
  ]);
});

test('sortRows by avg ascending', () => {
  expect(
    sortRows(
      sortData,
      totalStackedValues,
      'my_x_axis',
      SortSeriesType.Avg,
      true,
    ),
  ).toEqual([
    { row: { my_x_axis: 'abc', x: 1, y: 0, z: 2 }, totalStackedValue: 3 },
    { row: { my_x_axis: null, x: 4, y: 3, z: 7 }, totalStackedValue: 14 },
    { row: { my_x_axis: 'foo', x: null, y: 10, z: 5 }, totalStackedValue: 15 },
  ]);
});

test('sortRows by avg descending', () => {
  expect(
    sortRows(
      sortData,
      totalStackedValues,
      'my_x_axis',
      SortSeriesType.Avg,
      false,
    ),
  ).toEqual([
    { row: { my_x_axis: 'foo', x: null, y: 10, z: 5 }, totalStackedValue: 15 },
    { row: { my_x_axis: null, x: 4, y: 3, z: 7 }, totalStackedValue: 14 },
    { row: { my_x_axis: 'abc', x: 1, y: 0, z: 2 }, totalStackedValue: 3 },
  ]);
});

test('sortRows by min ascending', () => {
  expect(
    sortRows(
      sortData,
      totalStackedValues,
      'my_x_axis',
      SortSeriesType.Min,
      true,
    ),
  ).toEqual([
    { row: { my_x_axis: 'abc', x: 1, y: 0, z: 2 }, totalStackedValue: 3 },
    { row: { my_x_axis: null, x: 4, y: 3, z: 7 }, totalStackedValue: 14 },
    { row: { my_x_axis: 'foo', x: null, y: 10, z: 5 }, totalStackedValue: 15 },
  ]);
});

test('sortRows by min descending', () => {
  expect(
    sortRows(
      sortData,
      totalStackedValues,
      'my_x_axis',
      SortSeriesType.Min,
      false,
    ),
  ).toEqual([
    { row: { my_x_axis: 'foo', x: null, y: 10, z: 5 }, totalStackedValue: 15 },
    { row: { my_x_axis: null, x: 4, y: 3, z: 7 }, totalStackedValue: 14 },
    { row: { my_x_axis: 'abc', x: 1, y: 0, z: 2 }, totalStackedValue: 3 },
  ]);
});

test('sortRows by max ascending', () => {
  expect(
    sortRows(
      sortData,
      totalStackedValues,
      'my_x_axis',
      SortSeriesType.Max,
      true,
    ),
  ).toEqual([
    { row: { my_x_axis: 'abc', x: 1, y: 0, z: 2 }, totalStackedValue: 3 },
    { row: { my_x_axis: null, x: 4, y: 3, z: 7 }, totalStackedValue: 14 },
    { row: { my_x_axis: 'foo', x: null, y: 10, z: 5 }, totalStackedValue: 15 },
  ]);
});

test('sortRows by max descending', () => {
  expect(
    sortRows(
      sortData,
      totalStackedValues,
      'my_x_axis',
      SortSeriesType.Max,
      false,
    ),
  ).toEqual([
    { row: { my_x_axis: 'foo', x: null, y: 10, z: 5 }, totalStackedValue: 15 },
    { row: { my_x_axis: null, x: 4, y: 3, z: 7 }, totalStackedValue: 14 },
    { row: { my_x_axis: 'abc', x: 1, y: 0, z: 2 }, totalStackedValue: 3 },
  ]);
});

test('sortRows by the sum of specific columns descending', () => {
  expect(
    sortRows(
      sortData,
      totalStackedValues,
      'my_x_axis',
      { sumOfColumns: ['x', 'z'] },
      false,
    ),
  ).toEqual([
    { row: { my_x_axis: null, x: 4, y: 3, z: 7 }, totalStackedValue: 14 },
    { row: { my_x_axis: 'foo', x: null, y: 10, z: 5 }, totalStackedValue: 15 },
    { row: { my_x_axis: 'abc', x: 1, y: 0, z: 2 }, totalStackedValue: 3 },
  ]);
});

test('sortRows by the sum of specific columns ascending ignores the other columns', () => {
  // `y` would put `foo` last; only `x` and `z` count.
  expect(
    sortRows(
      sortData,
      totalStackedValues,
      'my_x_axis',
      { sumOfColumns: ['x', 'z'] },
      true,
    ),
  ).toEqual([
    { row: { my_x_axis: 'abc', x: 1, y: 0, z: 2 }, totalStackedValue: 3 },
    { row: { my_x_axis: 'foo', x: null, y: 10, z: 5 }, totalStackedValue: 15 },
    { row: { my_x_axis: null, x: 4, y: 3, z: 7 }, totalStackedValue: 14 },
  ]);
});

test('sortRows by the sum of specific columns puts rows with no value last when ascending', () => {
  expect(
    sortRows(
      sortData,
      totalStackedValues,
      'my_x_axis',
      { sumOfColumns: ['x'] },
      true,
    ),
  ).toEqual([
    { row: { my_x_axis: 'abc', x: 1, y: 0, z: 2 }, totalStackedValue: 3 },
    { row: { my_x_axis: null, x: 4, y: 3, z: 7 }, totalStackedValue: 14 },
    { row: { my_x_axis: 'foo', x: null, y: 10, z: 5 }, totalStackedValue: 15 },
  ]);
});

test('sortRows by the sum of specific columns puts rows with no value last when descending', () => {
  expect(
    sortRows(
      sortData,
      totalStackedValues,
      'my_x_axis',
      { sumOfColumns: ['x'] },
      false,
    ),
  ).toEqual([
    { row: { my_x_axis: null, x: 4, y: 3, z: 7 }, totalStackedValue: 14 },
    { row: { my_x_axis: 'abc', x: 1, y: 0, z: 2 }, totalStackedValue: 3 },
    { row: { my_x_axis: 'foo', x: null, y: 10, z: 5 }, totalStackedValue: 15 },
  ]);
});

test('sortAndFilterSeries by min ascending', () => {
  expect(
    sortAndFilterSeries(sortData, 'my_x_axis', [], SortSeriesType.Min, true),
  ).toEqual(['y', 'x', 'z']);
});

test('sortAndFilterSeries by min descending', () => {
  expect(
    sortAndFilterSeries(sortData, 'my_x_axis', [], SortSeriesType.Min, false),
  ).toEqual(['z', 'x', 'y']);
});

test('sortAndFilterSeries by max ascending', () => {
  expect(
    sortAndFilterSeries(sortData, 'my_x_axis', [], SortSeriesType.Max, true),
  ).toEqual(['x', 'z', 'y']);
});

test('sortAndFilterSeries by max descending', () => {
  expect(
    sortAndFilterSeries(sortData, 'my_x_axis', [], SortSeriesType.Max, false),
  ).toEqual(['y', 'z', 'x']);
});

test('sortAndFilterSeries by avg ascending', () => {
  expect(
    sortAndFilterSeries(sortData, 'my_x_axis', [], SortSeriesType.Avg, true),
  ).toEqual(['x', 'y', 'z']);
});

test('sortAndFilterSeries by avg descending', () => {
  expect(
    sortAndFilterSeries(sortData, 'my_x_axis', [], SortSeriesType.Avg, false),
  ).toEqual(['z', 'y', 'x']);
});

test('sortAndFilterSeries by sum ascending', () => {
  expect(
    sortAndFilterSeries(sortData, 'my_x_axis', [], SortSeriesType.Sum, true),
  ).toEqual(['x', 'y', 'z']);
});

test('sortAndFilterSeries by sum descending', () => {
  expect(
    sortAndFilterSeries(sortData, 'my_x_axis', [], SortSeriesType.Sum, false),
  ).toEqual(['z', 'y', 'x']);
});

test('sortAndFilterSeries by name ascending', () => {
  expect(
    sortAndFilterSeries(sortData, 'my_x_axis', [], SortSeriesType.Name, true),
  ).toEqual(['x', 'y', 'z']);
});

test('sortAndFilterSeries by name descending', () => {
  expect(
    sortAndFilterSeries(sortData, 'my_x_axis', [], SortSeriesType.Name, false),
  ).toEqual(['z', 'y', 'x']);
});
test('sortAndFilterSeries by name with numbers asc', () => {
  expect(
    sortAndFilterSeries(
      sortDataWithNumbers,
      'my_x_axis',
      [],
      SortSeriesType.Name,
      true,
    ),
  ).toEqual([
    '1',
    '1. January',
    '2',
    '2. February',
    '3',
    '3. March',
    '4',
    '4. April',
    '5',
    '5. May',
    '6',
    '6. June',
    '7',
    '7. July',
    '8',
    '8. August',
    '9',
    '9. September',
    '10',
    '10. October',
    '11',
    '11. November',
    '12',
    '12. December',
    'a',
    'c',
    'd',
  ]);
});
test('sortAndFilterSeries by name with numbers desc', () => {
  expect(
    sortAndFilterSeries(
      sortDataWithNumbers,
      'my_x_axis',
      [],
      SortSeriesType.Name,
      false,
    ),
  ).toEqual([
    'd',
    'c',
    'a',
    '12. December',
    '12',
    '11. November',
    '11',
    '10. October',
    '10',
    '9. September',
    '9',
    '8. August',
    '8',
    '7. July',
    '7',
    '6. June',
    '6',
    '5. May',
    '5',
    '4. April',
    '4',
    '3. March',
    '3',
    '2. February',
    '2',
    '1. January',
    '1',
  ]);
});

test('extractDataTotalValues excludes extraMetricLabels from the stacked total (#42701)', () => {
  const data: DataRecord[] = [
    { category: '1-3d', A: 32, B: 0, Sort: 2 },
    { category: '4-6d', A: 10, B: 5, Sort: 1 },
  ];
  const withoutExclusion = extractDataTotalValues(data, {
    stack: true,
    percentageThreshold: 0,
    xAxisCol: 'category',
  });
  // Reproduces the bug: the sort-only metric leaks into the total.
  expect(withoutExclusion.totalStackedValues).toEqual([34, 16]);

  const withExclusion = extractDataTotalValues(data, {
    stack: true,
    percentageThreshold: 0,
    xAxisCol: 'category',
    extraMetricLabels: ['Sort'],
  });
  expect(withExclusion.totalStackedValues).toEqual([32, 15]);
});

test('extractDataTotalValues still respects legendState alongside extraMetricLabels', () => {
  const data: DataRecord[] = [{ category: '1-3d', A: 32, B: 8, Sort: 2 }];
  const result = extractDataTotalValues(data, {
    stack: true,
    percentageThreshold: 0,
    xAxisCol: 'category',
    extraMetricLabels: ['Sort'],
    legendState: { A: true, B: false },
  });
  expect(result.totalStackedValues).toEqual([32]);
});

test("extractSeries orders rows by the sum of a metric's pivoted columns and hides those columns", () => {
  const data = [
    {
      genre: 'Action',
      PS4: 30,
      XOne: 20,
      'SUM(na_sales), PS4': 5,
      'SUM(na_sales), XOne': 3,
    },
    {
      genre: 'Puzzle',
      PS4: 5,
      XOne: 5,
      'SUM(na_sales), PS4': 20,
      'SUM(na_sales), XOne': 10,
    },
    {
      genre: 'Sports',
      PS4: 40,
      XOne: 10,
      'SUM(na_sales), PS4': 1,
      'SUM(na_sales), XOne': 1,
    },
  ];
  const [series, sortedTotals] = extractSeries(data, {
    xAxis: 'genre',
    extraMetricLabels: ['SUM(na_sales), PS4', 'SUM(na_sales), XOne'],
    totalStackedValues: [50, 10, 50],
    xAxisSortSeries: {
      sumOfColumns: ['SUM(na_sales), PS4', 'SUM(na_sales), XOne'],
    },
    xAxisSortSeriesAscending: false,
  });
  expect(series.map(({ name }) => name).sort()).toEqual(['PS4', 'XOne']);
  expect(series.find(({ name }) => name === 'PS4')?.data).toEqual([
    ['Puzzle', 5],
    ['Action', 30],
    ['Sports', 40],
  ]);
  expect(sortedTotals).toEqual([10, 50, 50]);
});

test('extractSeries fills stacked null gaps from the sorted neighbors, not the query order', () => {
  // Sorted by `sales` descending the rows come out S, P, Q, R. In query
  // order P and R sit next to the only defined `abc` value (Q), while S does
  // not; on the sorted axis it is the other way around for S and R.
  const data = [
    { genre: 'P', abc: null, sales: 10 },
    { genre: 'Q', abc: 5, sales: 1 },
    { genre: 'R', abc: null, sales: 0 },
    { genre: 'S', abc: null, sales: 20 },
  ];
  const [series] = extractSeries(data, {
    xAxis: 'genre',
    extraMetricLabels: ['sales'],
    stack: true,
    fillNeighborValue: 0,
    totalStackedValues: [0, 5, 0, 0],
    xAxisSortSeries: { sumOfColumns: ['sales'] },
    xAxisSortSeriesAscending: false,
  });
  expect(series).toHaveLength(1);
  expect(series[0].data).toEqual([
    ['S', null],
    ['P', 0],
    ['Q', 5],
    ['R', 0],
  ]);
});

test('extractSeries should generate a valid ECharts timeseries series object', () => {
  const data = [
    {
      __timestamp: '2000-01-01',
      Hulk: null,
      abc: 2,
    },
    {
      __timestamp: '2000-02-01',
      Hulk: 2,
      abc: 10,
    },
    {
      __timestamp: '2000-03-01',
      Hulk: 1,
      abc: 5,
    },
  ];
  const totalStackedValues = [2, 12, 6];
  expect(extractSeries(data, { totalStackedValues })).toEqual([
    [
      {
        id: 'Hulk',
        name: 'Hulk',
        data: [
          ['2000-01-01', null],
          ['2000-02-01', 2],
          ['2000-03-01', 1],
        ],
      },
      {
        id: 'abc',
        name: 'abc',
        data: [
          ['2000-01-01', 2],
          ['2000-02-01', 10],
          ['2000-03-01', 5],
        ],
      },
    ],
    totalStackedValues,
    1,
  ]);
});

// Regression for #36401: query results containing integers beyond
// Number.MAX_SAFE_INTEGER are parsed as native BigInt (see
// packages/superset-ui-core/src/connection/callApi/parseResponse.ts).
// In "Expand" (100%/contribution) stacking mode, the raw datum value is
// divided by the row's total, which throws if the datum is still a
// BigInt at that point even though the total itself is a Number.
test('extractSeries normalizes a BigInt datum value before dividing in Expand stack mode', () => {
  const data = [
    {
      __timestamp: '2000-01-01',
      metric_a: BigInt('9007199254740993'),
      metric_b: 10,
    },
  ];
  const totalStackedValues = [9007199254740993 + 10];

  expect(() =>
    extractSeries(data, {
      totalStackedValues,
      stack: StackControlsValue.Expand,
    }),
  ).not.toThrow();

  const [series] = extractSeries(data, {
    totalStackedValues,
    stack: StackControlsValue.Expand,
  });
  const metricA = series.find(s => s.id === 'metric_a');
  const expandedValue = (
    metricA?.data as [string, number][] | undefined
  )?.[0]?.[1];
  expect(expandedValue).toBeCloseTo(9007199254740993 / totalStackedValues[0]);
});

// Regression for #36401: the default series sort (SortSeriesType.Sum)
// calls lodash's sumBy across all rows for a given series name. If one
// row's metric value was parsed as BigInt and another row's value for
// the same series is a Number, summing them throws before extractSeries
// ever reaches the Expand-mode conversion.
test('extractSeries sorts series by sum without throwing when rows mix BigInt and Number values for the same series', () => {
  const data = [
    {
      __timestamp: '2000-01-01',
      a: BigInt('9007199254740993'),
    },
    {
      __timestamp: '2000-02-01',
      a: 5,
    },
  ];

  expect(() =>
    extractSeries(data, { sortSeriesType: SortSeriesType.Sum }),
  ).not.toThrow();

  const [series] = extractSeries(data, {
    sortSeriesType: SortSeriesType.Sum,
  });
  expect(series).toEqual([
    {
      id: 'a',
      name: 'a',
      data: [
        ['2000-01-01', 9007199254740992],
        ['2000-02-01', 5],
      ],
    },
  ]);
});

test('extractSeries should remove rows that have a null x-value', () => {
  const data = [
    {
      x: 1,
      Hulk: null,
      abc: 2,
    },
    {
      x: null,
      Hulk: 2,
      abc: 10,
    },
    {
      x: 2,
      Hulk: 1,
      abc: 5,
    },
  ];
  const totalStackedValues = [3, 12, 8];
  expect(
    extractSeries(data, {
      totalStackedValues,
      xAxis: 'x',
      removeNulls: true,
    }),
  ).toEqual([
    [
      {
        id: 'Hulk',
        name: 'Hulk',
        data: [[2, 1]],
      },
      {
        id: 'abc',
        name: 'abc',
        data: [
          [1, 2],
          [2, 5],
        ],
      },
    ],
    totalStackedValues,
    1,
  ]);
});

test('extractSeries should convert NULL x-values to NULL_STRING for categorical axis', () => {
  const data = [
    {
      browser: 'Firefox',
      count: 5,
    },
    {
      browser: null,
      count: 10,
    },
    {
      browser: 'Chrome',
      count: 8,
    },
  ];
  expect(
    extractSeries(data, {
      xAxis: 'browser',
      xAxisType: AxisType.Category,
    }),
  ).toEqual([
    [
      {
        id: 'count',
        name: 'count',
        data: [
          ['Firefox', 5],
          [NULL_STRING, 10],
          ['Chrome', 8],
        ],
      },
    ],
    [],
    5,
  ]);
});

test('extractSeries should do missing value imputation', () => {
  const data = [
    {
      __timestamp: '2000-01-01',
      abc: null,
    },
    {
      __timestamp: '2000-02-01',
      abc: null,
    },
    {
      __timestamp: '2000-03-01',
      abc: 1,
    },
    {
      __timestamp: '2000-04-01',
      abc: null,
    },
    {
      __timestamp: '2000-05-01',
      abc: null,
    },
    {
      __timestamp: '2000-06-01',
      abc: null,
    },
    {
      __timestamp: '2000-07-01',
      abc: 2,
    },
    {
      __timestamp: '2000-08-01',
      abc: 3,
    },
    {
      __timestamp: '2000-09-01',
      abc: null,
    },
    {
      __timestamp: '2000-10-01',
      abc: null,
    },
  ];
  const totalStackedValues = [0, 0, 1, 0, 0, 0, 2, 3, 0, 0];
  expect(
    extractSeries(data, { totalStackedValues, fillNeighborValue: 0 }),
  ).toEqual([
    [
      {
        id: 'abc',
        name: 'abc',
        data: [
          ['2000-01-01', null],
          ['2000-02-01', 0],
          ['2000-03-01', 1],
          ['2000-04-01', 0],
          ['2000-05-01', null],
          ['2000-06-01', 0],
          ['2000-07-01', 2],
          ['2000-08-01', 3],
          ['2000-09-01', 0],
          ['2000-10-01', null],
        ],
      },
    ],
    totalStackedValues,
    1,
  ]);
});

test('extractGroupbyLabel should join together multiple groupby labels', () => {
  expect(
    extractGroupbyLabel({
      datum: { a: 'abc', b: 'qwerty' },
      groupby: ['a', 'b'],
    }),
  ).toEqual('abc, qwerty');
});

test('extractGroupbyLabel should handle a single groupby', () => {
  expect(
    extractGroupbyLabel({ datum: { xyz: 'qqq' }, groupby: ['xyz'] }),
  ).toEqual('qqq');
});

test('extractGroupbyLabel should handle mixed types', () => {
  expect(
    extractGroupbyLabel({
      datum: { strcol: 'abc', intcol: 123, floatcol: 0.123, boolcol: true },
      groupby: ['strcol', 'intcol', 'floatcol', 'boolcol'],
    }),
  ).toEqual('abc, 123, 0.123, true');
});

test('extractGroupbyLabel should handle null and undefined groupby', () => {
  expect(
    extractGroupbyLabel({
      datum: { strcol: 'abc', intcol: 123, floatcol: 0.123, boolcol: true },
      groupby: null,
    }),
  ).toEqual('');
  expect(extractGroupbyLabel({})).toEqual('');
});

test('extractDataTotalValues sums numeric metric values across a stacked datum', () => {
  const { totalStackedValues, thresholdValues } = extractDataTotalValues(
    [{ __timestamp: '2000-01-01', metric_a: 10, metric_b: 20 }],
    { stack: true, percentageThreshold: 50, xAxisCol: '__timestamp' },
  );
  expect(totalStackedValues).toEqual([30]);
  expect(thresholdValues).toEqual([15]);
});

// Regression for #36401: query results containing integers beyond
// Number.MAX_SAFE_INTEGER are parsed as native BigInt (see
// packages/superset-ui-core/src/connection/callApi/parseResponse.ts).
// Summing a BigInt datum value against the Number accumulator here
// throws instead of producing a stacked total.
test('extractDataTotalValues sums a stacked datum containing a BigInt metric value without throwing', () => {
  const data: DataRecord[] = [
    {
      __timestamp: '2000-01-01',
      metric_a: 10,
      metric_b: BigInt('9007199254740993'),
    },
  ];
  const { totalStackedValues, thresholdValues } = extractDataTotalValues(data, {
    stack: true,
    percentageThreshold: 50,
    xAxisCol: '__timestamp',
  });
  // BigInt('9007199254740993') exceeds Number.MAX_SAFE_INTEGER, so
  // converting it to a Number loses precision (rounds to
  // 9007199254740992). The assertions reflect that expected,
  // best-effort numeric representation rather than exact BigInt math.
  expect(totalStackedValues).toEqual([9007199254741002]);
  expect(thresholdValues).toEqual([4503599627370501]);
});

test('extractShowValueIndexes should return the latest index for stack', () => {
  expect(
    extractShowValueIndexes(
      [
        {
          id: 'abc',
          name: 'abc',
          data: [
            ['2000-01-01', null],
            ['2000-02-01', 0],
            ['2000-03-01', 1],
            ['2000-04-01', 0],
            ['2000-05-01', null],
            ['2000-06-01', 0],
            ['2000-07-01', 2],
            ['2000-08-01', 3],
            ['2000-09-01', null],
            ['2000-10-01', null],
          ],
        },
        {
          id: 'def',
          name: 'def',
          data: [
            ['2000-01-01', null],
            ['2000-02-01', 0],
            ['2000-03-01', null],
            ['2000-04-01', 0],
            ['2000-05-01', null],
            ['2000-06-01', 0],
            ['2000-07-01', 2],
            ['2000-08-01', 3],
            ['2000-09-01', null],
            ['2000-10-01', 0],
          ],
        },
        {
          id: 'def',
          name: 'def',
          data: [
            ['2000-01-01', null],
            ['2000-02-01', null],
            ['2000-03-01', null],
            ['2000-04-01', null],
            ['2000-05-01', null],
            ['2000-06-01', 3],
            ['2000-07-01', null],
            ['2000-08-01', null],
            ['2000-09-01', null],
            ['2000-10-01', null],
          ],
        },
      ],
      { stack: true, onlyTotal: false, isHorizontal: false },
    ),
  ).toEqual({
    __default__: [undefined, 1, 0, 1, undefined, 2, 1, 1, undefined, 1],
  });
});

test('extractShowValueIndexes should handle the negative numbers for total only', () => {
  expect(
    extractShowValueIndexes(
      [
        {
          id: 'abc',
          name: 'abc',
          data: [
            ['2000-01-01', null],
            ['2000-02-01', 0],
            ['2000-03-01', -1],
            ['2000-04-01', 0],
            ['2000-05-01', null],
            ['2000-06-01', 0],
            ['2000-07-01', -2],
            ['2000-08-01', -3],
            ['2000-09-01', null],
            ['2000-10-01', null],
          ],
        },
        {
          id: 'def',
          name: 'def',
          data: [
            ['2000-01-01', null],
            ['2000-02-01', 0],
            ['2000-03-01', null],
            ['2000-04-01', 0],
            ['2000-05-01', null],
            ['2000-06-01', 0],
            ['2000-07-01', 2],
            ['2000-08-01', -3],
            ['2000-09-01', null],
            ['2000-10-01', 0],
          ],
        },
        {
          id: 'def',
          name: 'def',
          data: [
            ['2000-01-01', null],
            ['2000-02-01', 0],
            ['2000-03-01', null],
            ['2000-04-01', 1],
            ['2000-05-01', null],
            ['2000-06-01', 0],
            ['2000-07-01', -2],
            ['2000-08-01', 3],
            ['2000-09-01', null],
            ['2000-10-01', 0],
          ],
        },
      ],
      { stack: true, onlyTotal: true, isHorizontal: false },
    ),
  ).toEqual({
    __default__: [undefined, 1, 0, 2, undefined, 1, 1, 2, undefined, 1],
  });
});

test('extractShowValueIndexes should track topmost series independently per stack group (stackDimension)', () => {
  // Simulates 2 stack groups: 'groupA' (series indices 0, 1) and 'groupB' (series index 2).
  // With onlyTotal, each group's topmost positive series should be flagged independently.
  expect(
    extractShowValueIndexes(
      [
        {
          id: 'A-cat1',
          name: 'A-cat1',
          data: [
            ['Jan', 10],
            ['Feb', 5],
          ],
        },
        {
          id: 'A-cat2',
          name: 'A-cat2',
          data: [
            ['Jan', 20],
            ['Feb', 15],
          ],
        },
        {
          id: 'B-cat1',
          name: 'B-cat1',
          data: [
            ['Jan', 30],
            ['Feb', 25],
          ],
        },
      ],
      {
        stack: true,
        onlyTotal: true,
        isHorizontal: false,
        seriesStackIds: ['groupA', 'groupA', 'groupB'],
      },
    ),
  ).toEqual({
    groupA: [1, 1], // series index 1 is top of groupA for both data points
    groupB: [2, 2], // series index 2 is top of groupB for both data points
  });
});

test('extractShowValueIndexes should shift the indexes by the series rendered before them', () => {
  expect(
    extractShowValueIndexes(
      [
        {
          id: 'abc',
          name: 'abc',
          data: [
            ['Jan', 10],
            ['Feb', null],
          ],
        },
        {
          id: 'def',
          name: 'def',
          data: [
            ['Jan', 20],
            ['Feb', null],
          ],
        },
      ],
      { stack: true, onlyTotal: true, seriesIndexOffset: 3 },
    ),
  ).toEqual({ __default__: [4, undefined] });
});

test('extractShowValueIndexes should safely handle stack groups with prototype property names like __proto__ or constructor', () => {
  const result = extractShowValueIndexes(
    [
      {
        id: 'proto-series',
        name: 'proto-series',
        data: [
          ['Jan', 10],
          ['Feb', 20],
        ],
      },
      {
        id: 'ctor-series',
        name: 'ctor-series',
        data: [
          ['Jan', 30],
          ['Feb', 40],
        ],
      },
    ],
    {
      stack: true,
      onlyTotal: true,
      isHorizontal: false,
      seriesStackIds: ['__proto__', 'constructor'],
    },
  );

  expect(Object.prototype.hasOwnProperty.call(result, '__proto__')).toBe(true);
  expect(Object.prototype.hasOwnProperty.call(result, 'constructor')).toBe(
    true,
  );
  expect(Object.getOwnPropertyDescriptor(result, '__proto__')?.value).toEqual([
    0, 0,
  ]);
  expect(result['constructor']).toEqual([1, 1]);
});

const numberFormatter = getNumberFormatter();
const timeFormatter = getTimeFormatter();
test('formatSeriesName should handle missing values properly', () => {
  expect(formatSeriesName(undefined)).toEqual('<NULL>');
  expect(formatSeriesName(null)).toEqual('<NULL>');
});

test('formatSeriesName should handle string values properly', () => {
  expect(formatSeriesName('abc XYZ!')).toEqual('abc XYZ!');
});

test('formatSeriesName should handle boolean values properly', () => {
  expect(formatSeriesName(true)).toEqual('true');
});

test('formatSeriesName should use default formatting for numeric values without formatter', () => {
  expect(formatSeriesName(12345678.9)).toEqual('12345678.9');
});

test('formatSeriesName should use numberFormatter for numeric values when formatter is provided', () => {
  expect(formatSeriesName(12345678.9, { numberFormatter })).toEqual('12.3M');
});

test('formatSeriesName should use default formatting for date values without formatter', () => {
  expect(formatSeriesName(new Date('2020-09-11'))).toEqual(
    '2020-09-11T00:00:00.000Z',
  );
});

test('formatSeriesName should use timeFormatter for date values when formatter is provided', () => {
  expect(formatSeriesName(new Date('2020-09-11'), { timeFormatter })).toEqual(
    '2020-09-11 00:00:00',
  );
});

test('formatSeriesName should normalize non-UTC string based timestamp', () => {
  const annualTimeFormatter = getTimeFormatter('%Y');
  expect(
    formatSeriesName('1995-01-01 00:00:00.000000', {
      timeFormatter: annualTimeFormatter,
      coltype: GenericDataType.Temporal,
    }),
  ).toEqual('1995');
});

test('getLegendScrollDataIndex clamps saved scroll position to legend length', () => {
  expect(getLegendScrollDataIndex(12, 5)).toBe(4);
  expect(getLegendScrollDataIndex(undefined, 3)).toBe(0);
  expect(getLegendScrollDataIndex(2, 0)).toBe(0);
});

test('getLegendProps should return the correct props for scroll type with top orientation without zoom', () => {
  expect(
    getLegendProps(
      LegendType.Scroll,
      LegendOrientation.Top,
      true,
      theme,
      true,
      false,
    ),
  ).toEqual({
    show: true,
    top: 0,
    right: 0,
    orient: 'horizontal',
    type: 'scroll',
    ...expectedScrollThemeProps,
  });
});

test('getLegendProps should return the correct props for scroll type with top orientation with zoom', () => {
  expect(
    getLegendProps(
      LegendType.Scroll,
      LegendOrientation.Top,
      true,
      theme,
      true,
      true,
    ),
  ).toEqual({
    show: true,
    top: 0,
    right: 90,
    orient: 'horizontal',
    type: 'scroll',
    ...expectedScrollThemeProps,
  });
});

// #37286: a top-oriented legend shares the top-right corner with the
// zoomable toolbox, whose dataZoom icons reach ~67px in from the chart's
// right edge. Reserving less than that overlays the legend's All/Inv
// selector buttons on the zoom controls.
test('getLegendProps should reserve enough width to keep the legend selector clear of the zoomable toolbox', () => {
  const { right } = getLegendProps(
    LegendType.Scroll,
    LegendOrientation.Top,
    true,
    theme,
    true,
    true,
  );
  const TOOLBOX_ICONS_RIGHT_FOOTPRINT = 67;
  const SAFETY_MARGIN = 15;
  expect(right).toBeGreaterThan(TOOLBOX_ICONS_RIGHT_FOOTPRINT + SAFETY_MARGIN);
});

test('getLegendProps should return the correct props for plain type with left orientation', () => {
  expect(
    getLegendProps(LegendType.Plain, LegendOrientation.Left, true, theme, true),
  ).toEqual({
    show: true,
    left: 0,
    orient: 'vertical',
    type: 'plain',
    ...expectedThemeProps,
  });
});

test('getLegendProps should return the correct props for plain type with right orientation without zoom', () => {
  expect(
    getLegendProps(
      LegendType.Plain,
      LegendOrientation.Right,
      false,
      theme,
      true,
      false,
    ),
  ).toEqual({
    show: false,
    right: 0,
    top: 0,
    orient: 'vertical',
    type: 'plain',
    ...expectedThemeProps,
  });
});

test('getLegendProps should return the correct props for plain type with right orientation with zoom', () => {
  expect(
    getLegendProps(
      LegendType.Plain,
      LegendOrientation.Right,
      false,
      theme,
      true,
      true,
    ),
  ).toEqual({
    show: false,
    right: 0,
    top: 30,
    orient: 'vertical',
    type: 'plain',
    ...expectedThemeProps,
  });
});

test('getLegendProps should return the correct props for plain type with bottom orientation', () => {
  expect(
    getLegendProps(
      LegendType.Plain,
      LegendOrientation.Bottom,
      false,
      theme,
      true,
    ),
  ).toEqual({
    show: false,
    bottom: 0,
    right: 0,
    orient: 'horizontal',
    type: 'plain',
    ...expectedThemeProps,
  });
});

test('getLegendProps should return the correct props for plain type with top orientation', () => {
  expect(
    getLegendProps(LegendType.Plain, LegendOrientation.Top, false, theme),
  ).toEqual({
    show: false,
    top: 0,
    right: 0,
    orient: 'horizontal',
    type: 'plain',
    ...expectedThemeProps,
  });
});

test('getLegendProps omits All and Inv buttons when showSelectorLegend is false', () => {
  const legend = getLegendProps(
    LegendType.Plain,
    LegendOrientation.Top,
    true,
    theme,
    false,
  );
  expect(legend.selector).toBe(false);
});

test('getLegendLayoutResult keeps plain horizontal legends when they fit within two rows', () => {
  expect(
    getLegendLayoutResult({
      chartHeight: 400,
      chartWidth: 800,
      legendItems: ['Alpha', 'Beta', 'Gamma', 'Delta'],
      legendMargin: null,
      orientation: LegendOrientation.Top,
      show: true,
      theme,
      type: LegendType.Plain,
    }),
  ).toEqual({
    effectiveMargin: defaultLegendPadding[LegendOrientation.Top],
    effectiveType: LegendType.Plain,
  });
});

test('getLegendLayoutResult honors user-selected plain type for many horizontal legend items given ample width (#39540)', () => {
  // Regression contract for issue #39540: a legend with enough items to be
  // scrollable must still honor a user-selected plain type when the chart is
  // wide enough, instead of being unconditionally forced to scroll.
  const layout = getLegendLayoutResult({
    chartHeight: 600,
    chartWidth: 1600,
    legendItems: Array.from({ length: 10 }, (_, i) => `Series ${i + 1}`),
    legendMargin: null,
    orientation: LegendOrientation.Top,
    show: true,
    theme,
    type: LegendType.Plain,
  });

  expect(layout.effectiveType).toBe(LegendType.Plain);
  // One row of items fits, so only the base top padding is reserved.
  expect(layout.effectiveMargin).toBe(20);
});

test('getLegendLayoutResult keeps user-selected plain type for bottom-oriented legends when space allows', () => {
  expect(
    getLegendLayoutResult({
      chartHeight: 400,
      chartWidth: 800,
      legendItems: ['Alpha', 'Beta', 'Gamma', 'Delta'],
      legendMargin: null,
      orientation: LegendOrientation.Bottom,
      show: true,
      theme,
      type: LegendType.Plain,
    }),
  ).toEqual({
    effectiveMargin: defaultLegendPadding[LegendOrientation.Bottom],
    effectiveType: LegendType.Plain,
  });
});

test('getLegendLayoutResult passes a user-selected scroll type through untouched', () => {
  expect(
    getLegendLayoutResult({
      chartHeight: 400,
      chartWidth: 800,
      legendItems: ['Alpha', 'Beta'],
      legendMargin: null,
      orientation: LegendOrientation.Top,
      show: true,
      theme,
      type: LegendType.Scroll,
    }),
  ).toEqual({
    effectiveType: LegendType.Scroll,
  });
});

test('getLegendLayoutResult adds extra margin for wrapped plain horizontal legends', () => {
  const layout = getLegendLayoutResult({
    chartHeight: 400,
    chartWidth: 640,
    legendItems: [
      'This is a long legend label',
      'Another long legend label',
      'Third long legend label',
    ],
    legendMargin: null,
    orientation: LegendOrientation.Top,
    show: true,
    theme,
    type: LegendType.Plain,
  });

  expect(layout).toMatchObject({
    effectiveType: LegendType.Plain,
  });
  expect(layout.effectiveMargin).toBeGreaterThan(
    defaultLegendPadding[LegendOrientation.Top],
  );
});

test('getLegendLayoutResult keeps plain when horizontal plain legends exceed two rows', () => {
  const layout = getLegendLayoutResult({
    chartHeight: 400,
    chartWidth: 240,
    legendItems: [
      'This is a long legend label',
      'Another long legend label',
      'Third long legend label',
    ],
    legendMargin: null,
    orientation: LegendOrientation.Top,
    show: true,
    theme,
    type: LegendType.Plain,
  });

  expect(layout.effectiveType).toBe(LegendType.Plain);
  // Each label is wider than the available width, so the row estimate
  // overflows and falls back to one row per label: 20 + 2 * 24.
  expect(layout.effectiveMargin).toBe(68);
});

test('getLegendLayoutResult bounds reserved margin for overflowing horizontal legends so the plot is not collapsed', () => {
  const chartHeight = 200;
  const layout = getLegendLayoutResult({
    chartHeight,
    chartWidth: 100,
    legendItems: Array.from({ length: 100 }, (_, index) => `Series ${index}`),
    legendMargin: null,
    orientation: LegendOrientation.Top,
    show: true,
    theme,
    type: LegendType.Plain,
  });

  expect(layout.effectiveType).toBe(LegendType.Plain);
  expect(Number.isFinite(layout.effectiveMargin)).toBe(true);
  // 40% of the 200px chart height.
  expect(layout.effectiveMargin).toBe(80);
});

test('getLegendLayoutResult bounds reserved margin for long vertical legend labels so the plot is not collapsed', () => {
  const chartWidth = 1000;
  const layout = getLegendLayoutResult({
    chartHeight: 400,
    chartWidth,
    legendItems: ['A'.repeat(200)],
    legendMargin: null,
    orientation: LegendOrientation.Left,
    show: true,
    theme,
    type: LegendType.Plain,
  });

  expect(layout.effectiveType).toBe(LegendType.Plain);
  // 40% of the 1000px chart width.
  expect(layout.effectiveMargin).toBe(400);
});

test('getLegendLayoutResult keeps plain when a single horizontal plain legend item exceeds available width', () => {
  const layout = getLegendLayoutResult({
    chartHeight: 400,
    chartWidth: 260,
    legendItems: [
      'This is a ridiculously long legend label that should not fit on one line',
    ],
    legendMargin: null,
    orientation: LegendOrientation.Top,
    show: true,
    theme,
    type: LegendType.Plain,
  });

  expect(layout.effectiveType).toBe(LegendType.Plain);
  // Overflow fallback with a single label reserves no extra row: 20 + 0 * 24.
  expect(layout.effectiveMargin).toBe(20);
});

test('getLegendLayoutResult keeps plain when reserved horizontal width reduces plain legend capacity', () => {
  const availableWidth = getHorizontalLegendAvailableWidth({
    chartWidth: 265,
    orientation: LegendOrientation.Top,
    padding: { left: 20 },
    zoomable: true,
  });

  const layout = getLegendLayoutResult({
    availableWidth,
    chartHeight: 400,
    chartWidth: 265,
    legendItems: ['Alpha', 'Beta', 'Gamma'],
    legendMargin: null,
    orientation: LegendOrientation.Top,
    show: true,
    theme,
    type: LegendType.Plain,
  });

  expect(layout.effectiveType).toBe(LegendType.Plain);
  // 190px of available width wraps the three items onto three rows: 20 + 2 * 24.
  expect(layout.effectiveMargin).toBe(68);
});

test('getLegendLayoutResult keeps plain when horizontal legend selectors alone exceed available width', () => {
  const layout = getLegendLayoutResult({
    chartHeight: 400,
    chartWidth: 95,
    legendItems: ['A'],
    legendMargin: null,
    orientation: LegendOrientation.Top,
    show: true,
    theme,
    type: LegendType.Plain,
  });

  expect(layout.effectiveType).toBe(LegendType.Plain);
  // The selector alone overflows, so the fallback reserves one row: 20 + 0 * 24.
  expect(layout.effectiveMargin).toBe(20);
});

test('getLegendLayoutResult keeps plain vertical legends when they fit within a single column', () => {
  expect(
    getLegendLayoutResult({
      chartHeight: 400,
      chartWidth: 800,
      legendItems: ['Alpha', 'Beta', 'Gamma'],
      legendMargin: null,
      orientation: LegendOrientation.Left,
      show: true,
      theme,
      type: LegendType.Plain,
    }),
  ).toEqual({
    effectiveMargin: defaultLegendPadding[LegendOrientation.Left],
    effectiveType: LegendType.Plain,
  });
});

test('getLegendLayoutResult adds extra margin for wide vertical plain legends', () => {
  const layout = getLegendLayoutResult({
    chartHeight: 400,
    chartWidth: 800,
    legendItems: ['This is a very long legend label'],
    legendMargin: null,
    orientation: LegendOrientation.Left,
    show: true,
    theme,
    type: LegendType.Plain,
  });

  expect(layout).toMatchObject({
    effectiveType: LegendType.Plain,
  });
  expect(layout.effectiveMargin).toBeGreaterThan(
    defaultLegendPadding[LegendOrientation.Left],
  );
});

test('getLegendLayoutResult keeps plain when vertical plain legends exceed one column', () => {
  const layout = getLegendLayoutResult({
    chartHeight: 160,
    chartWidth: 800,
    legendItems: ['Alpha', 'Beta', 'Gamma', 'Delta', 'Epsilon'],
    legendMargin: null,
    orientation: LegendOrientation.Left,
    show: true,
    theme,
    type: LegendType.Plain,
  });

  expect(layout.effectiveType).toBe(LegendType.Plain);
  // The widest label needs 128px, under the 170px base left padding, so the
  // base padding wins.
  expect(layout.effectiveMargin).toBe(170);
});

test('getLegendLayoutResult keeps plain when vertical plain legend selectors exceed available width', () => {
  const layout = getLegendLayoutResult({
    chartHeight: 400,
    chartWidth: 300,
    legendItems: ['A', 'B', 'C'],
    legendMargin: null,
    orientation: LegendOrientation.Left,
    show: true,
    theme,
    type: LegendType.Plain,
  });

  expect(layout.effectiveType).toBe(LegendType.Plain);
  // The 128px selector requirement is clamped to 120px (40% of the 300px
  // width) and both stay under the 170px base left padding.
  expect(layout.effectiveMargin).toBe(170);
});

test('getLegendLayoutResult honors an explicit List selection with many series', () => {
  const manyItems = Array.from({ length: 40 }, (_, i) => `Series ${i + 1}`);

  const horizontal = getLegendLayoutResult({
    chartHeight: 400,
    chartWidth: 800,
    legendItems: manyItems,
    legendMargin: null,
    orientation: LegendOrientation.Top,
    show: true,
    theme,
    type: LegendType.Plain,
  });
  expect(horizontal.effectiveType).toBe(LegendType.Plain);

  const vertical = getLegendLayoutResult({
    chartHeight: 160,
    chartWidth: 800,
    legendItems: manyItems,
    legendMargin: null,
    orientation: LegendOrientation.Left,
    show: true,
    theme,
    type: LegendType.Plain,
  });
  expect(vertical.effectiveType).toBe(LegendType.Plain);
});

test('getLegendLayoutResult counts empty-string legend labels when estimating layout', () => {
  const layout = getLegendLayoutResult({
    chartHeight: 400,
    chartWidth: 116,
    legendItems: ['', 'A', 'B', 'C', 'D'],
    legendMargin: null,
    orientation: LegendOrientation.Top,
    show: true,
    showSelectors: false,
    theme,
    type: LegendType.Plain,
  });

  expect(layout.effectiveType).toBe(LegendType.Plain);
  // The empty label still occupies a slot, wrapping five items onto three
  // rows: 20 + 2 * 24.
  expect(layout.effectiveMargin).toBe(68);
});

test('resolveLegendLayout returns both raw and effective legend layout values', () => {
  expect(
    resolveLegendLayout({
      chartHeight: 400,
      chartWidth: 800,
      legendItems: ['Alpha', 'Beta'],
      legendMargin: null,
      orientation: LegendOrientation.Top,
      show: true,
      theme,
      type: LegendType.Plain,
    }),
  ).toEqual({
    effectiveLegendMargin: defaultLegendPadding[LegendOrientation.Top],
    effectiveLegendType: LegendType.Plain,
    legendLayout: {
      effectiveMargin: defaultLegendPadding[LegendOrientation.Top],
      effectiveType: LegendType.Plain,
    },
  });
});

test('getChartPadding should handle top default', () => {
  expect(getChartPadding(true, LegendOrientation.Top)).toEqual({
    bottom: 0,
    left: 0,
    right: 0,
    top: defaultLegendPadding[LegendOrientation.Top],
  });
});

test('getChartPadding should handle left default', () => {
  expect(getChartPadding(true, LegendOrientation.Left)).toEqual({
    bottom: 0,
    left: defaultLegendPadding[LegendOrientation.Left],
    right: 0,
    top: 0,
  });
});

test('getChartPadding should return the default padding when show is false', () => {
  expect(
    getChartPadding(false, LegendOrientation.Left, 100, {
      top: 10,
      bottom: 20,
      left: 30,
      right: 40,
    }),
  ).toEqual({
    bottom: 20,
    left: 30,
    right: 40,
    top: 10,
  });
});

test('getChartPadding should return the correct padding for left orientation', () => {
  expect(getChartPadding(true, LegendOrientation.Left, 100)).toEqual({
    bottom: 0,
    left: 100,
    right: 0,
    top: 0,
  });
  expect(
    getChartPadding(true, LegendOrientation.Left, 100, undefined, true),
  ).toEqual({
    bottom: 100,
    left: 0,
    right: 0,
    top: 0,
  });
});

test('getChartPadding should return the correct padding for right orientation', () => {
  expect(getChartPadding(true, LegendOrientation.Right, 50)).toEqual({
    bottom: 0,
    left: 0,
    right: 50,
    top: 0,
  });
  expect(
    getChartPadding(true, LegendOrientation.Right, 50, undefined, true),
  ).toEqual({
    bottom: 0,
    left: 0,
    right: 50,
    top: 0,
  });
});

test('getChartPadding should return the correct padding for top orientation', () => {
  expect(getChartPadding(true, LegendOrientation.Top, 20)).toEqual({
    bottom: 0,
    left: 0,
    right: 0,
    top: 20,
  });
  expect(
    getChartPadding(true, LegendOrientation.Top, 20, undefined, true),
  ).toEqual({
    bottom: 0,
    left: 0,
    right: 0,
    top: 20,
  });
});

test('getChartPadding should return the correct padding for bottom orientation', () => {
  expect(getChartPadding(true, LegendOrientation.Bottom, 10)).toEqual({
    bottom: 10,
    left: 0,
    right: 0,
    top: 0,
  });
  expect(
    getChartPadding(true, LegendOrientation.Bottom, 10, undefined, true),
  ).toEqual({
    bottom: 0,
    left: 10,
    right: 0,
    top: 0,
  });
});

test('dedupSeries should deduplicate ids in series', () => {
  expect(
    dedupSeries([
      {
        id: 'foo',
      },
      {
        id: 'bar',
      },
      {
        id: 'foo',
      },
      {
        id: 'foo',
      },
    ]),
  ).toEqual([
    { id: 'foo' },
    { id: 'bar' },
    { id: 'foo (1)' },
    { id: 'foo (2)' },
  ]);
});

test('sanitizeHtml should remove html tags from series name', () => {
  expect(sanitizeHtml(NULL_STRING)).toEqual('&lt;NULL&gt;');
});

test('getOverMaxHiddenFormatter should hide value if greater than max', () => {
  const formatter = getOverMaxHiddenFormatter({ max: 81000 });
  expect(formatter.format(84500)).toEqual('');
});
test('getOverMaxHiddenFormatter should show value if less or equal than max', () => {
  const formatter = getOverMaxHiddenFormatter({ max: 81000 });
  expect(formatter.format(81000)).toEqual('81000');
  expect(formatter.format(50000)).toEqual('50000');
});

test('calculateLowerLogTick', () => {
  expect(calculateLowerLogTick(1000000)).toEqual(1000000);
  expect(calculateLowerLogTick(456)).toEqual(100);
  expect(calculateLowerLogTick(100)).toEqual(100);
  expect(calculateLowerLogTick(99)).toEqual(10);
  expect(calculateLowerLogTick(2)).toEqual(1);
  expect(calculateLowerLogTick(0.005)).toEqual(0.001);
});

test('getAxisType without forced categorical', () => {
  expect(getAxisType(false, false, GenericDataType.Temporal)).toEqual(
    AxisType.Time,
  );
  expect(getAxisType(false, false, GenericDataType.Numeric)).toEqual(
    AxisType.Value,
  );
  expect(getAxisType(true, false, GenericDataType.Numeric)).toEqual(
    AxisType.Category,
  );
  expect(getAxisType(false, false, GenericDataType.Boolean)).toEqual(
    AxisType.Category,
  );
  expect(getAxisType(false, false, GenericDataType.String)).toEqual(
    AxisType.Category,
  );
});

test('getAxisType with forced categorical', () => {
  expect(getAxisType(false, true, GenericDataType.Numeric)).toEqual(
    AxisType.Category,
  );
});

test('getAxisType treats numeric as category for bar charts', () => {
  expect(
    (getAxisType as (...args: unknown[]) => AxisType)(
      false,
      false,
      GenericDataType.Numeric,
      EchartsTimeseriesSeriesType.Bar,
    ),
  ).toEqual(AxisType.Category);
  expect(
    (getAxisType as (...args: unknown[]) => AxisType)(
      false,
      false,
      GenericDataType.Numeric,
      EchartsTimeseriesSeriesType.Line,
    ),
  ).toEqual(AxisType.Value);
});

test('getAxisType does not coerce Numeric x-axis to Time regardless of values', () => {
  // Regression guard for echarts-timeseries-epoch-x-axis-labels investigation:
  // getAxisType only considers the coltype reported by the query, never the
  // actual values. Numeric coltype must stay on a Value axis so a future
  // change that introduces implicit temporal coercion is surfaced here.
  expect(getAxisType(false, false, GenericDataType.Numeric)).toEqual(
    AxisType.Value,
  );
  expect(getAxisType(false, false, GenericDataType.Temporal)).toEqual(
    AxisType.Time,
  );
  expect(getAxisType(false, false, GenericDataType.String)).toEqual(
    AxisType.Category,
  );
});

const xAxisLabel = '__timestamp';

test('getTemporalTickValues returns undefined for a non-time axis', () => {
  const data: DataRecord[] = [{ [xAxisLabel]: 1712361600000 }];
  expect(
    getTemporalTickValues(
      data,
      xAxisLabel,
      AxisType.Category,
      TimeGranularity.WEEK,
    ),
  ).toBeUndefined();
});

test('getTemporalTickValues returns undefined when there is no time grain', () => {
  const data: DataRecord[] = [{ [xAxisLabel]: 1712361600000 }];
  expect(
    getTemporalTickValues(data, xAxisLabel, AxisType.Time, undefined),
  ).toBeUndefined();
});

test('getTemporalTickValues returns undefined for a non-weekly time grain', () => {
  const data: DataRecord[] = [{ [xAxisLabel]: 1712361600000 }];
  expect(
    getTemporalTickValues(
      data,
      xAxisLabel,
      AxisType.Time,
      TimeGranularity.MONTH,
    ),
  ).toBeUndefined();
});

test('getTemporalTickValues returns sorted, de-duplicated bucket timestamps for numbers and Dates', () => {
  const t0 = Date.UTC(2026, 3, 6);
  const t1 = Date.UTC(2026, 3, 13);
  const data: DataRecord[] = [
    { [xAxisLabel]: t1 },
    { [xAxisLabel]: new Date(t0) },
    { [xAxisLabel]: t0 }, // duplicate of the Date row above
  ];
  expect(
    getTemporalTickValues(
      data,
      xAxisLabel,
      AxisType.Time,
      TimeGranularity.WEEK,
    ),
  ).toEqual([t0, t1]);
});

test('getTemporalTickValues parses a zoned ISO string as the instant it names', () => {
  const data: DataRecord[] = [{ [xAxisLabel]: '2026-04-06T00:00:00.000Z' }];
  expect(
    getTemporalTickValues(
      data,
      xAxisLabel,
      AxisType.Time,
      TimeGranularity.WEEK,
    ),
  ).toEqual([Date.UTC(2026, 3, 6)]);
});

test('getTemporalTickValues parses a zone-less datetime string as local time, matching ECharts', () => {
  const data: DataRecord[] = [{ [xAxisLabel]: '2026-04-06T00:00:00' }];
  expect(
    getTemporalTickValues(
      data,
      xAxisLabel,
      AxisType.Time,
      TimeGranularity.WEEK,
    ),
  ).toEqual([new Date(2026, 3, 6, 0, 0, 0).getTime()]);
});

test('getTemporalTickValues parses a bare date string as local midnight, matching ECharts rather than native Date', () => {
  // `new Date('2026-04-06')` is UTC, but ECharts parses it as local time.
  // jest.config.js fixes the test TZ to America/New_York, so they disagree.
  const data: DataRecord[] = [{ [xAxisLabel]: '2026-04-06' }];
  const localMidnight = new Date(2026, 3, 6).getTime();
  expect(localMidnight).not.toEqual(new Date('2026-04-06').getTime());
  expect(
    getTemporalTickValues(
      data,
      xAxisLabel,
      AxisType.Time,
      TimeGranularity.WEEK,
    ),
  ).toEqual([localMidnight]);
});

test('getTemporalTickValues drops unparseable or nullish values and returns undefined when none remain', () => {
  const data: DataRecord[] = [
    { [xAxisLabel]: 'not-a-date' },
    { [xAxisLabel]: null },
  ];
  expect(
    getTemporalTickValues(
      data,
      xAxisLabel,
      AxisType.Time,
      TimeGranularity.WEEK,
    ),
  ).toBeUndefined();
});

test('capTickMarks returns values unchanged when within the cap', () => {
  const values = [1, 2, 3];
  expect(capTickMarks(values, 60)).toEqual(values);
});

test('capTickMarks downsamples to every step-th value when the last value already lands on the step', () => {
  const values = Array.from({ length: 261 }, (_, i) => i);
  // step = ceil(261 / 60) = 5, and 260 is already a multiple of 5, so
  // nothing needs to be appended for the last bucket.
  expect(capTickMarks(values, 60)).toEqual(
    Array.from({ length: 53 }, (_, i) => i * 5),
  );
});

test('capTickMarks appends the last value when it does not land on the step', () => {
  const values = Array.from({ length: 262 }, (_, i) => i);
  // step = ceil(262 / 60) = 5, stepping lands on 0..260, and the true last
  // value (261) is appended on top since it isn't a multiple of 5.
  expect(capTickMarks(values, 60)).toEqual([
    ...Array.from({ length: 53 }, (_, i) => i * 5),
    261,
  ]);
});

test('capTickMarks maxTicks is not a hard bound once the last value has to be appended', () => {
  const values = Array.from({ length: 300 }, (_, i) => i);
  // step = ceil(300 / 60) = 5, which already lands on 60 stepped values
  // (0..295) plus the appended last value (299), totaling 61 — one over
  // maxTicks. Keeping the true last bucket wins over a hard cap.
  expect(capTickMarks(values, 60)).toHaveLength(61);
});

test('getMinAndMaxFromBounds returns empty object when not truncating', () => {
  expect(
    getMinAndMaxFromBounds(
      AxisType.Value,
      false,
      10,
      100,
      EchartsTimeseriesSeriesType.Bar,
    ),
  ).toEqual({});
});

test('getMinAndMaxFromBounds returns empty object for categorical axis', () => {
  expect(
    getMinAndMaxFromBounds(
      AxisType.Category,
      false,
      10,
      100,
      EchartsTimeseriesSeriesType.Bar,
    ),
  ).toEqual({});
});

test('getMinAndMaxFromBounds returns empty object for time axis', () => {
  expect(
    getMinAndMaxFromBounds(
      AxisType.Time,
      false,
      10,
      100,
      EchartsTimeseriesSeriesType.Bar,
    ),
  ).toEqual({});
});

test('getMinAndMaxFromBounds returns dataMin/dataMax for non-bar charts', () => {
  expect(
    getMinAndMaxFromBounds(
      AxisType.Value,
      true,
      undefined,
      undefined,
      EchartsTimeseriesSeriesType.Line,
    ),
  ).toEqual({
    min: 'dataMin',
    max: 'dataMax',
  });
});

test('getMinAndMaxFromBounds returns bound without scale for non-bar charts', () => {
  expect(
    getMinAndMaxFromBounds(
      AxisType.Value,
      true,
      10,
      undefined,
      EchartsTimeseriesSeriesType.Line,
    ),
  ).toEqual({
    min: 10,
    max: 'dataMax',
  });
});

test('getMinAndMaxFromBounds returns scale when truncating without bounds', () => {
  expect(
    getMinAndMaxFromBounds(
      AxisType.Value,
      true,
      undefined,
      undefined,
      EchartsTimeseriesSeriesType.Bar,
    ),
  ).toEqual({ scale: true });
});

test('getMinAndMaxFromBounds returns automatic upper bound when truncating', () => {
  expect(
    getMinAndMaxFromBounds(
      AxisType.Value,
      true,
      10,
      undefined,
      EchartsTimeseriesSeriesType.Bar,
    ),
  ).toEqual({
    min: 10,
    scale: true,
  });
});

test('getMinAndMaxFromBounds returns automatic lower bound when truncating', () => {
  expect(
    getMinAndMaxFromBounds(
      AxisType.Value,
      true,
      undefined,
      100,
      EchartsTimeseriesSeriesType.Bar,
    ),
  ).toEqual({
    max: 100,
    scale: true,
  });
});

test('getTimeCompareStackId returns the defaultId when timeCompare is empty', () => {
  const result = getTimeCompareStackId('default', []);
  expect(result).toEqual('default');
});

test('getTimeCompareStackId returns the defaultId when no value in timeCompare is included in name', () => {
  const result = getTimeCompareStackId(
    'default',
    ['compare1', 'compare2'],
    'test__name',
  );
  expect(result).toEqual('default');
});

test('getTimeCompareStackId returns the first value in timeCompare that is included in name', () => {
  const result = getTimeCompareStackId(
    'default',
    ['compare1', 'compare2'],
    'test__compare1',
  );
  expect(result).toEqual('compare1');
});

test('getTimeCompareStackId handles name being a number', () => {
  const result = getTimeCompareStackId('default', ['123', '456'], 123);
  expect(result).toEqual('123');
});

const forecastValue = [
  {
    data: [0, 1],
    seriesId: 'foo',
  },
  {
    data: [0, 2],
    seriesId: 'bar',
  },
];

test('extractTooltipKeys with rich tooltip', () => {
  const result = extractTooltipKeys(forecastValue, 1, true, false);
  expect(result).toEqual(['foo', 'bar']);
});

test('extractTooltipKeys with rich tooltip and sorting by metrics', () => {
  const result = extractTooltipKeys(forecastValue, 1, true, true);
  expect(result).toEqual(['bar', 'foo']);
});

test('extractTooltipKeys sorts a clamped point by its originalValue', () => {
  const result = extractTooltipKeys(
    [
      { data: [0, 10], seriesId: 'plain' },
      {
        data: { value: [0, 30], originalValue: 33.2 },
        value: [0, 30],
        seriesId: 'clamped',
      },
      { data: [0, 5], seriesId: 'small' },
    ],
    1,
    true,
    true,
  );
  expect(result).toEqual(['clamped', 'plain', 'small']);
});

test('extractTooltipKeys sorts a series with no value at the hovered point last', () => {
  const result = extractTooltipKeys(
    [
      { data: [0, 5], seriesId: 'five' },
      { data: [0, null], seriesId: 'null' },
      { data: [0, 10], seriesId: 'ten' },
      { data: [0, 7], seriesId: 'seven' },
    ],
    1,
    true,
    true,
  );
  expect(result).toEqual(['ten', 'seven', 'five', 'null']);
});

test('extractTooltipKeys with non-rich tooltip', () => {
  const result = extractTooltipKeys(forecastValue, 1, false, false);
  expect(result).toEqual(['foo']);
});

test('getAreaScaledSymbolSize maps the value extent to the size range', () => {
  // smallest value renders at the minimum diameter
  expect(getAreaScaledSymbolSize(10, [10, 40], [5, 30])).toBe(5);
  // largest value renders at the maximum diameter
  expect(getAreaScaledSymbolSize(40, [10, 40], [5, 30])).toBe(30);
});

test('getAreaScaledSymbolSize scales area, not diameter', () => {
  // the midpoint value's *area* is halfway between the min and max areas
  const midSize = getAreaScaledSymbolSize(25, [10, 40], [5, 30]);
  expect(midSize ** 2).toBeCloseTo((5 ** 2 + 30 ** 2) / 2);
});

test('getAreaScaledSymbolSize clamps values outside the extent', () => {
  expect(getAreaScaledSymbolSize(-100, [10, 40], [5, 30])).toBe(5);
  expect(getAreaScaledSymbolSize(1000, [10, 40], [5, 30])).toBe(30);
});

test('getAreaScaledSymbolSize handles degenerate extents and bad values', () => {
  const midAreaSize = Math.sqrt((5 ** 2 + 30 ** 2) / 2);
  expect(getAreaScaledSymbolSize(7, [7, 7], [5, 30])).toBeCloseTo(midAreaSize);
  expect(getAreaScaledSymbolSize(NaN, [10, 40], [5, 30])).toBeCloseTo(
    midAreaSize,
  );
});

// jsdom does not implement canvas measurement, so stub document.createElement
// to hand back a fake 2d context whose measureText call count/args we can
// assert on -- that's the only way to observe a cache hit vs. a recompute.
const stubCanvasMeasureText = () => {
  const measureText = jest.fn((text: string) => ({ width: text.length * 7 }));
  const createElementSpy = jest
    .spyOn(document, 'createElement')
    .mockImplementation(
      () => ({ getContext: () => ({ font: '', measureText }) }) as never,
    );
  return { measureText, restore: () => createElementSpy.mockRestore() };
};

test('measureTextWidth caching caches by [fontFamily, fontSizeSM, text] and skips remeasuring on a hit', () => {
  const { measureText, restore } = stubCanvasMeasureText();
  try {
    expect(measureTextWidth('Category A', theme)).toBe(70);
    expect(measureTextWidth('Category A', theme)).toBe(70);
    expect(measureText).toHaveBeenCalledTimes(1);

    // A different theme is a different cache key, so it does remeasure.
    measureTextWidth('Category A', { ...theme, fontSizeSM: 20 });
    expect(measureText).toHaveBeenCalledTimes(2);
  } finally {
    restore();
  }
});

test('measureTextWidth caching evicts the least-recently-used entry once the cache is full', () => {
  const { measureText, restore } = stubCanvasMeasureText();
  try {
    // Fill the cache (2000 entries) then measure one more distinct label --
    // whichever key gets evicted must be remeasured on its next lookup.
    for (let i = 0; i < 2000; i += 1) {
      measureTextWidth(`label-${i}`, theme);
    }
    measureText.mockClear();

    measureTextWidth('one-too-many', theme);
    expect(measureText).toHaveBeenCalledTimes(1);

    // The oldest entry (label-0) was evicted to make room, so it recomputes.
    measureTextWidth('label-0', theme);
    expect(measureText).toHaveBeenCalledTimes(2);

    // A more recently used entry is still cached.
    measureTextWidth('label-1999', theme);
    expect(measureText).toHaveBeenCalledTimes(2);
  } finally {
    restore();
  }
});

test('measureTextInkWidth uses the ink extent when it exceeds the advance width', () => {
  const getContext = jest
    .spyOn(HTMLCanvasElement.prototype, 'getContext')
    .mockReturnValue({
      measureText: () => ({
        width: 10,
        actualBoundingBoxLeft: 5,
        actualBoundingBoxRight: 45,
      }),
    } as never);
  try {
    expect(measureTextInkWidth('label', theme)).toBe(50);
  } finally {
    getContext.mockRestore();
  }
});

test('measureTextInkWidth keeps the advance width when it exceeds the ink extent', () => {
  const getContext = jest
    .spyOn(HTMLCanvasElement.prototype, 'getContext')
    .mockReturnValue({
      measureText: () => ({
        width: 30,
        actualBoundingBoxLeft: 0,
        actualBoundingBoxRight: 20,
      }),
    } as never);
  try {
    expect(measureTextInkWidth('label', theme)).toBe(30);
  } finally {
    getContext.mockRestore();
  }
});

test('measureTextInkWidth falls back to the advance width when bounding-box metrics are absent', () => {
  const getContext = jest
    .spyOn(HTMLCanvasElement.prototype, 'getContext')
    .mockReturnValue({ measureText: () => ({ width: 42 }) } as never);
  try {
    const width = measureTextInkWidth('label', theme);
    expect(width).not.toBeNaN();
    expect(width).toBe(42);
  } finally {
    getContext.mockRestore();
  }
});

test('measureTextInkWidth falls back to an approximate width when canvas is unavailable', () => {
  const getContext = jest
    .spyOn(HTMLCanvasElement.prototype, 'getContext')
    .mockReturnValue(null);
  try {
    expect(measureTextInkWidth('label', theme)).toBeCloseTo(
      'label'.length * theme.fontSizeSM * 0.62,
    );
  } finally {
    getContext.mockRestore();
  }
});

test('measureTextInkWidth measures with the theme small font', () => {
  let capturedFont = '';
  const getContext = jest
    .spyOn(HTMLCanvasElement.prototype, 'getContext')
    .mockReturnValue({
      set font(value: string) {
        capturedFont = value;
      },
      get font() {
        return capturedFont;
      },
      measureText: () => ({ width: 1 }),
    } as never);
  try {
    measureTextInkWidth('label', theme);
    expect(capturedFont).toBe(`${theme.fontSizeSM}px ${theme.fontFamily}`);
  } finally {
    getContext.mockRestore();
  }
});

test('sortRows by axis value is case-sensitive', () => {
  const rows = [
    { my_x_axis: 'a', y: 1 },
    { my_x_axis: 'B', y: 2 },
  ];
  expect(
    sortRows(rows, [1, 2], 'my_x_axis', { axisValue: true }, true).map(
      ({ row }) => row.my_x_axis,
    ),
  ).toEqual(['B', 'a']);
  expect(
    sortRows(rows, [1, 2], 'my_x_axis', SortSeriesType.Name, true).map(
      ({ row }) => row.my_x_axis,
    ),
  ).toEqual(['a', 'B']);
});

const getLegendTooltipCallbacks = (
  tooltip: ReturnType<typeof getTruncatedLegendTooltip> | undefined,
) => {
  const { formatter, position } = tooltip ?? {};
  if (typeof formatter !== 'function' || typeof position !== 'function') {
    throw new Error('Expected legend tooltip formatter and position callbacks');
  }
  return {
    format: (name: string) =>
      formatter(
        { componentType: 'legend', legendIndex: 0, name, $vars: ['name'] },
        '',
      ),
    position: (
      rect: { x: number; y: number; width: number; height: number } | null,
      contentSize: [number, number],
      viewSize: [number, number] = [800, 600],
    ) => {
      const result = position([5, 5], {} as never, null, rect, {
        contentSize,
        viewSize,
      });
      if (!Array.isArray(result)) {
        throw new Error('Expected the legend tooltip position as [x, y]');
      }
      return result;
    },
  };
};

const ALL_LEGEND_ORIENTATIONS = [
  LegendOrientation.Top,
  LegendOrientation.Bottom,
  LegendOrientation.Left,
  LegendOrientation.Right,
];

test('getLegendProps leaves legend text untouched unless maxLegendTextWidth is passed', () => {
  ALL_LEGEND_ORIENTATIONS.forEach(orientation => {
    const legend = getLegendProps(LegendType.Scroll, orientation, true, theme);
    expect(legend.textStyle).toBeUndefined();
    expect(legend.tooltip).toBeUndefined();
  });
});

test('getLegendProps keeps padding-based truncation without a tooltip when not opted in', () => {
  const legend = getLegendProps(
    LegendType.Plain,
    LegendOrientation.Left,
    true,
    theme,
    true,
    false,
    undefined,
    { left: 150 },
  );
  expect(legend.textStyle).toEqual({ overflow: 'truncate', width: 105 });
  expect(legend.tooltip).toBeUndefined();
});

test('getLegendProps truncates text and adds a tooltip in every orientation when opted in', () => {
  ALL_LEGEND_ORIENTATIONS.forEach(orientation => {
    const legend = getLegendProps(
      LegendType.Scroll,
      orientation,
      true,
      theme,
      true,
      false,
      undefined,
      undefined,
      180,
    );
    expect(legend.textStyle).toEqual({ overflow: 'truncate', width: 180 });
    expect(legend.tooltip).toEqual(expect.objectContaining({ show: true }));
  });
});

test('getLegendProps caps opted-in vertical legend text at the padding width', () => {
  const legend = getLegendProps(
    LegendType.Plain,
    LegendOrientation.Right,
    true,
    theme,
    true,
    false,
    undefined,
    { right: 150 },
    250,
  );
  expect(legend.textStyle).toEqual({ overflow: 'truncate', width: 105 });
});

test('getLegendProps ignores a non-positive maxLegendTextWidth', () => {
  const legend = getLegendProps(
    LegendType.Plain,
    LegendOrientation.Top,
    true,
    theme,
    true,
    false,
    undefined,
    undefined,
    0,
  );
  expect(legend.textStyle).toBeUndefined();
  expect(legend.tooltip).toBeUndefined();
});

test('getLegendProps passes legendState through when opting in to truncation', () => {
  const legend = getLegendProps(
    LegendType.Scroll,
    LegendOrientation.Top,
    true,
    theme,
    true,
    false,
    { 'Hidden slice': false },
    undefined,
    200,
  );
  expect(legend.selected).toEqual({ 'Hidden slice': false });
});

test('getTruncatedLegendTooltip only shows names wider than the text width', () => {
  const fits = 'Legend fits';
  const tooLong = 'A legend item name that is much too long to fit';
  const { format } = getLegendTooltipCallbacks(
    getTruncatedLegendTooltip(measureTextWidth(fits, theme), theme),
  );
  expect(format(fits)).toBe('');
  expect(format(tooLong)).toBe(tooLong);
});

test('getTruncatedLegendTooltip HTML-escapes the full name', () => {
  const { format } = getLegendTooltipCallbacks(
    getTruncatedLegendTooltip(1, theme),
  );
  expect(format('<img src=x onerror=alert(1)> long name')).toBe(
    '&lt;img src=x onerror=alert(1)&gt; long name',
  );
});

test('getTruncatedLegendTooltip wraps long names instead of overflowing', () => {
  expect(getTruncatedLegendTooltip(100, theme).extraCssText).toContain(
    'max-width',
  );
});

test('getTruncatedLegendTooltip centers the tooltip above the hovered item', () => {
  const { position } = getLegendTooltipCallbacks(
    getTruncatedLegendTooltip(100, theme),
  );
  // center = 100 + 80 / 2 - 60 / 2 = 110; above = 50 - 24 - 8 = 18
  expect(position({ x: 100, y: 50, width: 80, height: 20 }, [60, 24])).toEqual([
    110, 18,
  ]);
});

test('getTruncatedLegendTooltip flips below a top legend item with no room above', () => {
  const { position } = getLegendTooltipCallbacks(
    getTruncatedLegendTooltip(100, theme),
  );
  // below = 2 + 20 + 8 = 30
  expect(position({ x: 100, y: 2, width: 80, height: 20 }, [60, 24])).toEqual([
    110, 30,
  ]);
});

test('getTruncatedLegendTooltip keeps the tooltip inside the chart horizontally', () => {
  const { position } = getLegendTooltipCallbacks(
    getTruncatedLegendTooltip(100, theme),
  );
  expect(position({ x: 780, y: 50, width: 80, height: 20 }, [120, 24])[0]).toBe(
    680,
  );
  expect(position({ x: 0, y: 50, width: 10, height: 20 }, [120, 24])[0]).toBe(
    0,
  );
  // A tooltip wider than the chart is pinned to the left edge, never negative.
  expect(position({ x: 100, y: 50, width: 80, height: 20 }, [900, 24])[0]).toBe(
    0,
  );
});

test('getTruncatedLegendTooltip falls back to the pointer when no item rect is given', () => {
  const { position } = getLegendTooltipCallbacks(
    getTruncatedLegendTooltip(100, theme),
  );
  // x: 5 - 20 / 2 clamped to 0; y: 5 - 10 - 8 < 0, so flipped to 5 + 0 + 8
  expect(position(null, [20, 10])).toEqual([0, 13]);
});

test('getLegendTextWidthBudget reserves room for icon, pager and selectors', () => {
  // 600 - 16 gutter - 25 icon - 5 icon gap = 554
  expect(
    getLegendTextWidthBudget({
      chartWidth: 600,
      maxWidth: 1000,
      showSelectors: false,
      type: LegendType.Plain,
    }),
  ).toBe(554);
  // minus 80 for the scroll pager
  expect(
    getLegendTextWidthBudget({
      chartWidth: 600,
      maxWidth: 1000,
      showSelectors: false,
      type: LegendType.Scroll,
    }),
  ).toBe(474);
  // minus 122 more for the All/Inverse selector and its gap
  expect(
    getLegendTextWidthBudget({
      chartWidth: 600,
      maxWidth: 1000,
      showSelectors: true,
      type: LegendType.Scroll,
    }),
  ).toBe(352);
});

test('getLegendTextWidthBudget is capped by maxWidth and never negative', () => {
  expect(
    getLegendTextWidthBudget({
      chartWidth: 2000,
      maxWidth: 250,
      type: LegendType.Scroll,
    }),
  ).toBe(250);
  expect(
    getLegendTextWidthBudget({
      chartWidth: 100,
      maxWidth: 250,
      type: LegendType.Scroll,
    }),
  ).toBe(0);
});

test('getLegendLayoutResult reserves space for capped rather than full legend names', () => {
  const args = {
    chartHeight: 600,
    chartWidth: 800,
    legendItems: Array.from(
      { length: 10 },
      (_, i) =>
        `Category ${i} with an extremely long descriptive name that keeps going`,
    ),
    legendMargin: null,
    orientation: LegendOrientation.Top,
    show: true,
    theme,
    type: LegendType.Plain,
  };
  const uncapped = getLegendLayoutResult(args).effectiveMargin ?? 0;
  const capped =
    getLegendLayoutResult({ ...args, maxLabelWidth: 100 }).effectiveMargin ?? 0;
  expect(capped).toBeLessThan(uncapped);
});

test('getLegendLayoutResult sizes vertical legends from capped names', () => {
  const args = {
    chartHeight: 600,
    chartWidth: 2000,
    legendItems: [
      'A vertical legend entry whose name is far longer than the cap allows for',
    ],
    legendMargin: null,
    orientation: LegendOrientation.Left,
    show: true,
    showSelectors: false,
    theme,
    type: LegendType.Plain,
  };
  // 100px of text plus the 45px gutter stays under the 170px default margin.
  expect(
    getLegendLayoutResult({ ...args, maxLabelWidth: 100 }).effectiveMargin,
  ).toBe(defaultLegendPadding[LegendOrientation.Left]);
  expect(getLegendLayoutResult(args).effectiveMargin).toBeGreaterThan(
    defaultLegendPadding[LegendOrientation.Left],
  );
});

test('sortRows leaves hidden columns out of an aggregate sort', () => {
  // plotted totals A=100 and B=10; the hidden tooltip column must not flip them
  const rows = [
    { my_x_axis: 'A', rev: 100, profit: 0 },
    { my_x_axis: 'B', rev: 10, profit: 1000 },
  ];
  const sorted = sortRows(
    rows,
    [100, 10],
    'my_x_axis',
    SortSeriesType.Sum,
    false,
    ['profit'],
  );
  expect(sorted.map(({ row }) => row.my_x_axis)).toEqual(['A', 'B']);
});

test('sortRows still counts a hidden column the sort explicitly targets', () => {
  const rows = [
    { my_x_axis: 'A', rev: 100, profit: 0 },
    { my_x_axis: 'B', rev: 10, profit: 1000 },
  ];
  const sorted = sortRows(
    rows,
    [100, 10],
    'my_x_axis',
    { sumOfColumns: ['profit'] },
    false,
    ['profit'],
  );
  expect(sorted.map(({ row }) => row.my_x_axis)).toEqual(['B', 'A']);
});

test('getDerivedSeriesPatternIndex gives each offset a stable index', () => {
  const offsetIndexes: Record<string, number> = {};
  expect(getDerivedSeriesPatternIndex(offsetIndexes, '1 week ago')).toBe(1);
  expect(getDerivedSeriesPatternIndex(offsetIndexes, '1 year ago')).toBe(2);
  expect(getDerivedSeriesPatternIndex(offsetIndexes, '1 week ago')).toBe(1);
  expect(offsetIndexes).toEqual({ '1 week ago': 1, '1 year ago': 2 });
});

test('getDerivedSeriesDashPattern cycles through the visible patterns', () => {
  const count = DERIVED_SERIES_DASH_PATTERNS.length;
  expect(getDerivedSeriesDashPattern(0)).toBe(DERIVED_SERIES_DASH_PATTERNS[0]);
  expect(getDerivedSeriesDashPattern(1)).toBe(DERIVED_SERIES_DASH_PATTERNS[1]);
  expect(getDerivedSeriesDashPattern(count + 2)).toBe(
    DERIVED_SERIES_DASH_PATTERNS[2],
  );
});

test.each([
  [['dashed'] as const],
  [['dotted'] as const],
  [['dashed', 'dotted'] as const],
])(
  'getDerivedSeriesDashPattern never returns a line style the author uses: %s',
  takenLineTypes => {
    const patterns = DERIVED_SERIES_DASH_PATTERNS.map((_, index) =>
      getDerivedSeriesDashPattern(index, takenLineTypes),
    );

    takenLineTypes.forEach(lineType =>
      expect(patterns).not.toContain(lineType),
    );
    // every pattern that is left is still handed out
    expect(new Set(patterns).size).toBe(
      DERIVED_SERIES_DASH_PATTERNS.length - takenLineTypes.length,
    );
  },
);

test('getDerivedSeriesDashPattern uses the patterns unlike the style of the author first', () => {
  // the first two time comparisons of a chart have the indexes 1 and 2
  expect([
    getDerivedSeriesDashPattern(1, ['dashed']),
    getDerivedSeriesDashPattern(2, ['dashed']),
  ]).toEqual(['dotted', [2, 10]]);
  expect([
    getDerivedSeriesDashPattern(1, ['dotted']),
    getDerivedSeriesDashPattern(2, ['dotted']),
  ]).toEqual([
    [6, 15],
    [20, 3],
  ]);
});

test('getDerivedSeriesDashPattern keeps its order when the author picked no style', () => {
  const count = DERIVED_SERIES_DASH_PATTERNS.length;
  Array.from({ length: count * 2 }, (_, index) => index).forEach(index =>
    expect(getDerivedSeriesDashPattern(index, [])).toBe(
      DERIVED_SERIES_DASH_PATTERNS[index % count],
    ),
  );
});

test('getSeriesLineTypes looks a series up by name and lists the styles in use', () => {
  const { getLineType, takenLineTypes } = getSeriesLineTypes(
    ['Budget', 'Both'],
    ['Forecast', 'Both', 7],
  );

  expect(getLineType('Budget')).toBe('dashed');
  expect(getLineType('Forecast')).toBe('dotted');
  expect(getLineType('Both')).toBe('dashed');
  expect(getLineType('Actual')).toBeUndefined();
  expect(takenLineTypes).toEqual(['dashed', 'dotted']);
});

test.each([[undefined], [null], ['Budget'], [[]]])(
  'getSeriesLineTypes treats %p as no series',
  value => {
    const { getLineType, takenLineTypes } = getSeriesLineTypes(value, value);

    expect(getLineType('Budget')).toBeUndefined();
    expect(takenLineTypes).toEqual([]);
  },
);
