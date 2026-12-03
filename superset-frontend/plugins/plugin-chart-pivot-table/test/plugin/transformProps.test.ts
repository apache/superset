/*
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

import { ChartProps, QueryFormData } from '@superset-ui/core';
import { supersetTheme } from '@apache-superset/core/theme';
import transformProps from '../../src/plugin/transformProps';
import { MetricsLayoutEnum, QueryData } from '../../src/types';

const setDataMask = jest.fn();
const formData = {
  groupbyRows: ['row1', 'row2'],
  groupbyColumns: ['col1', 'col2'],
  metrics: ['metric1', 'metric2'],
  tableRenderer: 'Table With Subtotal',
  colOrder: 'key_a_to_z',
  rowOrder: 'key_a_to_z',
  transposePivot: true,
  combineMetric: true,
  rowSubtotalPosition: true,
  colSubtotalPosition: true,
  colTotals: true,
  rowTotals: true,
  valueFormat: 'SMART_NUMBER',
  metricsLayout: MetricsLayoutEnum.COLUMNS,
  viz_type: '',
  datasource: '',
  conditionalFormatting: [],
  dateFormat: '',
  legacy_order_by: 'count',
  order_desc: true,
  currencyFormat: { symbol: 'USD', symbolPosition: 'prefix' },
};
const chartProps = new ChartProps<QueryFormData>({
  formData,
  width: 800,
  height: 600,
  queriesData: [
    {
      data: [{ name: 'Hulk', sum__num: 1, __timestamp: 599616000000 }],
      colnames: ['name', 'sum__num', '__timestamp'],
      coltypes: [1, 0, 2],
    },
  ],
  hooks: { setDataMask },
  filterState: { selectedFilters: {} },
  datasource: { verboseMap: {}, columnFormats: {} },
  theme: supersetTheme,
});

test('should pass through formData props for viz', () => {
  const result = transformProps(chartProps) as ReturnType<
    typeof transformProps
  >;
  expect(result.width).toBe(800);
  expect(result.height).toBe(600);
  expect(result.groupbyRows).toEqual(['row1', 'row2']);
  expect(result.groupbyColumns).toEqual(['col1', 'col2']);
  expect(result.metrics).toEqual(['metric1', 'metric2']);
  expect(result.metricsLayout).toBe(MetricsLayoutEnum.COLUMNS);
  expect(result.currencyFormat).toEqual({
    symbol: 'USD',
    symbolPosition: 'prefix',
  });
  // data is the per-level QueryData[] (split/synthesized), not raw rows.
  expect(Array.isArray(result.data)).toBe(true);
  result.data.forEach((level: QueryData) => {
    expect(level).toHaveProperty('groupby');
    expect(level).toHaveProperty('data');
  });
});

test('should pass through showValuesAs', () => {
  const cp = new ChartProps<QueryFormData>({
    formData: { ...formData, showValuesAs: 'percent_total' },
    width: 800,
    height: 600,
    queriesData: [
      {
        data: [{ name: 'Hulk', sum__num: 1, __timestamp: 599616000000 }],
        colnames: ['name', 'sum__num', '__timestamp'],
        coltypes: [1, 0, 2],
      },
    ],
    hooks: { setDataMask },
    filterState: { selectedFilters: {} },
    datasource: { verboseMap: {}, columnFormats: {} },
    theme: supersetTheme,
  });

  const result = transformProps(cp) as ReturnType<typeof transformProps>;
  expect(result.showValuesAs).toBe('percent_total');
});

test('non-additive: transformProps splits the GROUPING SETS result by level', () => {
  const gm = (col: string) => `${col}__superset_grouping`;
  const localFormData = {
    ...formData,
    combineMetric: false,
    transposePivot: false,
    metricsLayout: MetricsLayoutEnum.ROWS,
    groupbyRows: ['region'],
    groupbyColumns: [],
    colTotals: true,
    rowTotals: true,
    metrics: ['m'], // saved-metric string -> non-additive
  };
  const cp = new ChartProps<QueryFormData>({
    formData: localFormData as unknown as QueryFormData,
    width: 800,
    height: 600,
    queriesData: [
      {
        // One combined GROUPING SETS result: leaf rows (region marker 0) +
        // grand total row (region marker 1).
        data: [
          { region: 'US', m: 0.25, [gm('region')]: 0 },
          { region: 'EU', m: 0.5, [gm('region')]: 0 },
          // A ratio's provider-computed total is not the sum of cell ratios.
          { region: null, m: 0.4, [gm('region')]: 1 },
        ],
        colnames: ['region', 'm', gm('region')],
        coltypes: [1, 0, 0],
      },
    ],
    hooks: { setDataMask },
    filterState: { selectedFilters: {} },
    datasource: { verboseMap: {}, columnFormats: {} },
    theme: supersetTheme,
  });

  const result = transformProps(cp) as ReturnType<typeof transformProps>;
  const grand = result.data.find(
    (d: QueryData) =>
      d.groupby.rows.length === 0 && d.groupby.columns.length === 0,
  )!;
  const leaf = result.data.find((d: QueryData) => d.groupby.rows.length === 1)!;
  // Markers stripped; rows routed to the correct level.
  expect(grand.data).toEqual([{ region: null, m: 0.4 }]);
  expect(leaf.data).toEqual([
    { region: 'US', m: 0.25 },
    { region: 'EU', m: 0.5 },
  ]);
});

test('should pass AUTO mode through for per-cell detection (single currency data)', () => {
  const autoFormData = {
    ...formData,
    currencyFormat: { symbol: 'AUTO', symbolPosition: 'prefix' },
  };
  const autoChartProps = new ChartProps<QueryFormData>({
    formData: autoFormData,
    width: 800,
    height: 600,
    queriesData: [
      {
        data: [
          { country: 'USA', currency: 'USD', revenue: 100 },
          { country: 'Canada', currency: 'USD', revenue: 200 },
          { country: 'Mexico', currency: 'usd', revenue: 150 },
        ],
        colnames: ['country', 'currency', 'revenue'],
        coltypes: [1, 1, 0],
      },
    ],
    hooks: { setDataMask },
    filterState: { selectedFilters: {} },
    datasource: {
      verboseMap: {},
      columnFormats: {},
      currencyCodeColumn: 'currency',
    },
    theme: supersetTheme,
  });

  const result = transformProps(autoChartProps);
  // AUTO mode should be preserved for per-cell detection in PivotTableChart
  expect(result.currencyFormat).toEqual({
    symbol: 'AUTO',
    symbolPosition: 'prefix',
  });
  // currencyCodeColumn should be passed through for per-cell detection
  expect(result.currencyCodeColumn).toBe('currency');
});

test('should pass AUTO mode through for per-cell detection (mixed currency data)', () => {
  const autoFormData = {
    ...formData,
    currencyFormat: { symbol: 'AUTO', symbolPosition: 'prefix' },
  };
  const autoChartProps = new ChartProps<QueryFormData>({
    formData: autoFormData,
    width: 800,
    height: 600,
    queriesData: [
      {
        data: [
          { country: 'USA', currency: 'USD', revenue: 100 },
          { country: 'UK', currency: 'GBP', revenue: 200 },
          { country: 'France', currency: 'EUR', revenue: 150 },
        ],
        colnames: ['country', 'currency', 'revenue'],
        coltypes: [1, 1, 0],
      },
    ],
    hooks: { setDataMask },
    filterState: { selectedFilters: {} },
    datasource: {
      verboseMap: {},
      columnFormats: {},
      currencyCodeColumn: 'currency',
    },
    theme: supersetTheme,
  });

  const result = transformProps(autoChartProps);
  // AUTO mode should be preserved - per-cell detection happens in PivotTableChart
  expect(result.currencyFormat).toEqual({
    symbol: 'AUTO',
    symbolPosition: 'prefix',
  });
  expect(result.currencyCodeColumn).toBe('currency');
});

test('should pass AUTO mode through when no currency column is defined', () => {
  const autoFormData = {
    ...formData,
    currencyFormat: { symbol: 'AUTO', symbolPosition: 'prefix' },
  };
  const autoChartProps = new ChartProps<QueryFormData>({
    formData: autoFormData,
    width: 800,
    height: 600,
    queriesData: [
      {
        data: [
          { country: 'USA', revenue: 100 },
          { country: 'UK', revenue: 200 },
        ],
        colnames: ['country', 'revenue'],
        coltypes: [1, 0],
      },
    ],
    hooks: { setDataMask },
    filterState: { selectedFilters: {} },
    datasource: {
      verboseMap: {},
      columnFormats: {},
      // No currencyCodeColumn defined
    },
    theme: supersetTheme,
  });

  const result = transformProps(autoChartProps);
  expect(result.currencyFormat).toEqual({
    symbol: 'AUTO',
    symbolPosition: 'prefix',
  });
  // currencyCodeColumn should be undefined when not configured
  expect(result.currencyCodeColumn).toBeUndefined();
});

test('should handle empty data gracefully in AUTO mode', () => {
  const autoFormData = {
    ...formData,
    currencyFormat: { symbol: 'AUTO', symbolPosition: 'prefix' },
  };
  const autoChartProps = new ChartProps<QueryFormData>({
    formData: autoFormData,
    width: 800,
    height: 600,
    queriesData: [
      {
        data: [],
        colnames: ['country', 'currency', 'revenue'],
        coltypes: [1, 1, 0],
      },
    ],
    hooks: { setDataMask },
    filterState: { selectedFilters: {} },
    datasource: {
      verboseMap: {},
      columnFormats: {},
      currencyCodeColumn: 'currency',
    },
    theme: supersetTheme,
  });

  const result = transformProps(autoChartProps);
  expect(result.currencyFormat).toEqual({
    symbol: 'AUTO',
    symbolPosition: 'prefix',
  });
  expect(result.currencyCodeColumn).toBe('currency');
});

test('should preserve static currency format when not using AUTO mode', () => {
  const staticFormData = {
    ...formData,
    currencyFormat: { symbol: 'EUR', symbolPosition: 'suffix' },
  };
  const staticChartProps = new ChartProps<QueryFormData>({
    formData: staticFormData,
    width: 800,
    height: 600,
    queriesData: [
      {
        data: [
          { country: 'USA', currency: 'USD', revenue: 100 },
          { country: 'UK', currency: 'GBP', revenue: 200 },
        ],
        colnames: ['country', 'currency', 'revenue'],
        coltypes: [1, 1, 0],
      },
    ],
    hooks: { setDataMask },
    filterState: { selectedFilters: {} },
    datasource: {
      verboseMap: {},
      columnFormats: {},
      currencyCodeColumn: 'currency',
    },
    theme: supersetTheme,
  });

  const result = transformProps(staticChartProps);
  expect(result.currencyFormat).toEqual({
    symbol: 'EUR',
    symbolPosition: 'suffix',
  });
});

test('should pass default row/column expansion depth through to the renderer', () => {
  const expansionChartProps = new ChartProps<QueryFormData>({
    formData: {
      ...formData,
      defaultRowExpansionDepth: 2,
      defaultColExpansionDepth: 1,
    },
    width: 800,
    height: 600,
    queriesData: [
      {
        data: [{ name: 'Hulk', sum__num: 1, __timestamp: 599616000000 }],
        colnames: ['name', 'sum__num', '__timestamp'],
        coltypes: [1, 0, 2],
      },
    ],
    hooks: { setDataMask },
    filterState: { selectedFilters: {} },
    datasource: { verboseMap: {}, columnFormats: {} },
    theme: supersetTheme,
  });

  const result = transformProps(expansionChartProps);
  expect(result.defaultRowExpansionDepth).toBe(2);
  expect(result.defaultColExpansionDepth).toBe(1);
});

test('should map conditional formatting rules to metricColorFormatters with correct colors', () => {
  const formattingFormData = {
    ...formData,
    conditionalFormatting: [
      {
        colorScheme: '#ACE1C4',
        column: 'country',
        operator: '=',
        targetValue: 'country',
      },
      {
        colorScheme: '#5ac189',
        column: 'revenue',
        operator: '=',
        targetValue: 'revenue',
      },
    ],
  };
  const formattingChartProps = new ChartProps<QueryFormData>({
    formData: formattingFormData,
    width: 800,
    height: 600,
    queriesData: [
      {
        data: [
          { country: 'USA', currency: 'USD', revenue: 100 },
          { country: 'UK', currency: 'GBP', revenue: 200 },
        ],
        colnames: ['country', 'currency', 'revenue'],
        coltypes: [1, 1, 0],
      },
    ],
    hooks: { setDataMask },
    filterState: { selectedFilters: {} },
    datasource: {
      verboseMap: {},
      columnFormats: {},
      currencyCodeColumn: 'currency',
    },
    theme: supersetTheme,
  });

  const result = transformProps(formattingChartProps);
  const column1Formatting = result.metricColorFormatters[0].column;
  const column2Formatting = result.metricColorFormatters[1].column;
  expect(
    result.metricColorFormatters[0].getColorFromValue(column1Formatting),
  ).toEqual('#ACE1C4FF');
  expect(
    result.metricColorFormatters[1].getColorFromValue(column2Formatting),
  ).toEqual('#5ac189FF');
});

/**
 * Color scales must be built from the values the pivot renders (leaf cells and
 * subtotal cells alike), not from the raw response rows. See issue #43084:
 * with the reference distribution taken from the leaf rows only, a subtotal
 * cell -- the largest value in its column -- fell outside the scale's
 * [min, max] and got no color at all, while smaller leaf cells were colored.
 */
const colorScaleChartProps = (conditionalFormatting: unknown[]) =>
  new ChartProps<QueryFormData>({
    formData: {
      ...formData,
      combineMetric: false,
      transposePivot: false,
      // Metrics on columns with row dimensions, so the leaf and subtotal cells
      // are drawn as colored body cells and the grand total lands in the
      // uncolored Total row.
      metricsLayout: MetricsLayoutEnum.COLUMNS,
      groupbyRows: ['region', 'city'],
      groupbyColumns: [],
      rowSubTotals: true,
      colTotals: true,
      rowTotals: false,
      conditionalFormatting,
      metrics: [
        {
          expressionType: 'SIMPLE',
          aggregate: 'SUM',
          column: { column_name: 'v' },
          label: 'v',
        },
      ],
    } as unknown as QueryFormData,
    width: 800,
    height: 600,
    queriesData: [
      {
        data: [
          { region: 'A', city: 'A1', v: 10 },
          { region: 'A', city: 'A2', v: 5 },
          { region: 'B', city: 'B1', v: 3 },
        ],
        colnames: ['region', 'city', 'v'],
        coltypes: [1, 1, 0],
      },
    ],
    hooks: { setDataMask },
    filterState: { selectedFilters: {} },
    datasource: { verboseMap: {}, columnFormats: {} },
    theme: supersetTheme,
  });

const alphaOf = (color: string | undefined) => {
  expect(typeof color).toBe('string');
  return parseInt((color as string).slice(-2), 16);
};

test('color scale covers subtotal cell values, not just leaf rows (#43084)', () => {
  const result = transformProps(
    colorScaleChartProps([
      { colorScheme: '#FF0000', column: 'v', operator: 'None' },
    ]),
  );
  const { getColorFromValue } = result.metricColorFormatters[0];
  // Colored cells: leaves 3/5/10 and region subtotals A = 15, B = 3.
  const alphas = [3, 5, 10, 15].map(value => alphaOf(getColorFromValue(value)));
  expect(alphas).toEqual([...alphas].sort((a, b) => a - b));
  // The subtotal is the darkest cell in the column, not an uncolored one.
  expect(alphas[3]).toBeGreaterThan(alphas[2]);
  // The grand total (18) is drawn in the uncolored Total row, so it stays out
  // of the scale rather than stretching it.
  expect(getColorFromValue(18)).toBeUndefined();
});

test('bounded color scale gradient spans the rendered cell values (#43084)', () => {
  const result = transformProps(
    colorScaleChartProps([
      { colorScheme: '#FF0000', column: 'v', operator: '>', targetValue: 0 },
    ]),
  );
  const { getColorFromValue } = result.metricColorFormatters[0];
  const alphas = [3, 5, 10, 15].map(value => alphaOf(getColorFromValue(value)));
  // Strictly increasing: no cell saturates early because the gradient's
  // extreme is the largest rendered value rather than the largest leaf row.
  alphas.forEach((alpha, i) => {
    if (i > 0) {
      expect(alpha).toBeGreaterThan(alphas[i - 1]);
    }
  });
});

test('additive metrics: synthesizes rollup levels from a single leaf query', () => {
  const additiveFormData = {
    ...formData,
    combineMetric: false,
    transposePivot: false,
    metricsLayout: MetricsLayoutEnum.ROWS,
    groupbyRows: ['region'],
    groupbyColumns: [],
    colTotals: true,
    rowTotals: true,
    metrics: [
      {
        expressionType: 'SIMPLE',
        aggregate: 'SUM',
        column: { column_name: 'v' },
        label: 'v',
      },
    ],
  };
  const additiveChartProps = new ChartProps<QueryFormData>({
    formData: additiveFormData as unknown as QueryFormData,
    width: 800,
    height: 600,
    queriesData: [
      {
        data: [
          { region: 'US', v: 10 },
          { region: 'EU', v: 5 },
        ],
        colnames: ['region', 'v'],
        coltypes: [1, 0],
      },
    ],
    hooks: { setDataMask },
    filterState: { selectedFilters: {} },
    datasource: { verboseMap: {}, columnFormats: {} },
    theme: supersetTheme,
  });

  const result = transformProps(additiveChartProps);
  // One query produced multiple synthesized rollup levels.
  expect(result.data.length).toBeGreaterThan(1);
  // Grand-total level: region collapsed -> v = 10 + 5 = 15.
  const grand = result.data.find(
    (d: QueryData) =>
      d.groupby.rows.length === 0 && d.groupby.columns.length === 0,
  )!;
  expect(grand.data[0].v).toBe(15);
  // Leaf level keeps per-region values.
  const leaf = result.data.find((d: QueryData) => d.groupby.rows.length === 1)!;
  expect(leaf.data).toEqual([
    { region: 'US', v: 10 },
    { region: 'EU', v: 5 },
  ]);
});

test('conditional formatting scales over leaf cells only, not rollup totals', () => {
  const gm = (col: string) => `${col}__superset_grouping`;
  // `metrics` below is a plain string, i.e. a saved-metric reference.
  // `isClientAggregatableMetric` treats every string as non-additive no matter what it is
  // named, because form data does not reveal the aggregate behind a saved
  // metric -- so a saved metric labelled "SUM(sales)" (as in the report this
  // regression comes from) takes the non-additive path despite the name. That
  // path issues a single GROUPING SETS query whose result carries the rollup
  // levels alongside the leaf rows, so with both totals toggles on the grand
  // total (100) is part of that result.
  const row = (
    productLine: string | null,
    dealSize: string | null,
    sales: number,
  ) => ({
    product_line: productLine,
    deal_size: dealSize,
    'SUM(sales)': sales,
    [gm('product_line')]: productLine === null ? 1 : 0,
    [gm('deal_size')]: dealSize === null ? 1 : 0,
  });
  const totalsChartProps = new ChartProps<QueryFormData>({
    formData: {
      ...formData,
      combineMetric: false,
      transposePivot: false,
      metricsLayout: MetricsLayoutEnum.ROWS,
      groupbyRows: ['product_line'],
      groupbyColumns: ['deal_size'],
      metrics: ['SUM(sales)'],
      colTotals: true,
      rowTotals: true,
      conditionalFormatting: [
        {
          colorScheme: '#ACE1C4',
          column: 'SUM(sales)',
          operator: '>',
          targetValue: 0,
        },
      ],
    },
    width: 800,
    height: 600,
    queriesData: [
      {
        data: [
          // leaf cells
          row('Classic Cars', 'Small', 10),
          row('Classic Cars', 'Large', 20),
          row('Motorcycles', 'Small', 30),
          row('Motorcycles', 'Large', 40),
          // row totals
          row('Classic Cars', null, 30),
          row('Motorcycles', null, 70),
          // column totals
          row(null, 'Small', 40),
          row(null, 'Large', 60),
          // grand total
          row(null, null, 100),
        ],
        colnames: [
          'product_line',
          'deal_size',
          'SUM(sales)',
          gm('product_line'),
          gm('deal_size'),
        ],
        coltypes: [1, 1, 0, 0, 0],
      },
    ],
    hooks: { setDataMask },
    filterState: { selectedFilters: {} },
    datasource: { verboseMap: {}, columnFormats: {} },
    theme: supersetTheme,
  });

  const { getColorFromValue } =
    transformProps(totalsChartProps).metricColorFormatters[0];
  // The largest leaf cell must be fully saturated. Including the grand total
  // in the domain would stretch it to 100 and leave this cell washed out.
  expect(getColorFromValue(40)).toEqual('#ACE1C4FF');
});

test('conditional formatting on the additive path uses the raw leaf query rows', () => {
  // Counterpart to the test above for the additive fast path. Its query returns
  // the leaf rows only and the rollup levels are synthesized on the client;
  // with subtotals off, only the leaf level is drawn as colored cells, so the
  // client-side totals must stay out of the domain.
  const additiveChartProps = new ChartProps<QueryFormData>({
    formData: {
      ...formData,
      combineMetric: false,
      transposePivot: false,
      metricsLayout: MetricsLayoutEnum.ROWS,
      groupbyRows: ['product_line'],
      groupbyColumns: ['deal_size'],
      metrics: [
        {
          expressionType: 'SIMPLE',
          aggregate: 'SUM',
          column: { column_name: 'sales' },
          label: 'SUM(sales)',
        },
      ],
      colTotals: true,
      rowTotals: true,
      conditionalFormatting: [
        {
          colorScheme: '#ACE1C4',
          column: 'SUM(sales)',
          operator: '>',
          targetValue: 0,
        },
      ],
    },
    width: 800,
    height: 600,
    queriesData: [
      {
        data: [
          {
            product_line: 'Classic Cars',
            deal_size: 'Small',
            'SUM(sales)': 10,
          },
          {
            product_line: 'Classic Cars',
            deal_size: 'Large',
            'SUM(sales)': 20,
          },
          { product_line: 'Motorcycles', deal_size: 'Small', 'SUM(sales)': 30 },
          { product_line: 'Motorcycles', deal_size: 'Large', 'SUM(sales)': 40 },
        ],
        colnames: ['product_line', 'deal_size', 'SUM(sales)'],
        coltypes: [1, 1, 0],
      },
    ],
    hooks: { setDataMask },
    filterState: { selectedFilters: {} },
    datasource: { verboseMap: {}, columnFormats: {} },
    theme: supersetTheme,
  });

  const { getColorFromValue } =
    transformProps(additiveChartProps).metricColorFormatters[0];
  // Scale spans the leaf cells (max 40), never the client-side grand total 100.
  expect(getColorFromValue(40)).toEqual('#ACE1C4FF');
});

/**
 * The scale must span exactly the cells the renderer draws and colors. With
 * region (A, B) on rows, deal size (S, L) on columns and leaves 1/2/4/8, the
 * levels are:
 *   - leaves: 1, 2, 4, 8
 *   - per-size, region collapsed: S = 5, L = 10
 *   - per-region, size collapsed: A = 3, B = 12
 *   - grand total: 15
 * The metric axis's collapsed level (`[metric]`) is a subtotal there, drawn
 * only with that axis's subtotals on. The other axis's collapsed level is its
 * uncolored "Total" row/column, and the grand total is never colored.
 */
const renderedRangeChartProps = (
  overrides: Record<string, unknown>,
  leafRows: Record<string, string | number>[] = [
    { region: 'A', deal_size: 'S', v: 1 },
    { region: 'A', deal_size: 'L', v: 2 },
    { region: 'B', deal_size: 'S', v: 4 },
    { region: 'B', deal_size: 'L', v: 8 },
  ],
) =>
  new ChartProps<QueryFormData>({
    formData: {
      ...formData,
      combineMetric: false,
      transposePivot: false,
      groupbyRows: ['region'],
      groupbyColumns: ['deal_size'],
      colTotals: true,
      rowTotals: true,
      rowSubTotals: false,
      colSubTotals: false,
      metrics: [
        {
          expressionType: 'SIMPLE',
          aggregate: 'SUM',
          column: { column_name: 'v' },
          label: 'v',
        },
      ],
      conditionalFormatting: [
        { colorScheme: '#FF0000', column: 'v', operator: 'None' },
      ],
      ...overrides,
    } as unknown as QueryFormData,
    width: 800,
    height: 600,
    queriesData: [
      {
        data: leafRows,
        colnames: Object.keys(leafRows[0]),
        coltypes: Object.keys(leafRows[0]).map(key => (key === 'v' ? 0 : 1)),
      },
    ],
    hooks: { setDataMask },
    filterState: { selectedFilters: {} },
    datasource: { verboseMap: {}, columnFormats: {} },
    theme: supersetTheme,
  });

test.each([
  // Metrics on rows: the per-size level is the `[metric]` row subtotal.
  [MetricsLayoutEnum.ROWS, false, false, 8],
  [MetricsLayoutEnum.ROWS, true, false, 10],
  // Column subtotals add nothing with a single column dimension: the only
  // shorter column level is the uncolored Total column (3, 12).
  [MetricsLayoutEnum.ROWS, false, true, 8],
  [MetricsLayoutEnum.ROWS, true, true, 10],
  // Metrics on columns: the per-region level is the `[metric]` column
  // subtotal, and the per-size level is the uncolored Total row.
  [MetricsLayoutEnum.COLUMNS, false, false, 8],
  [MetricsLayoutEnum.COLUMNS, true, false, 8],
  [MetricsLayoutEnum.COLUMNS, false, true, 12],
  [MetricsLayoutEnum.COLUMNS, true, true, 12],
])(
  'color scale spans the rendered cells (metrics on %s, rowSubTotals=%s, colSubTotals=%s)',
  (metricsLayout, rowSubTotals, colSubTotals, expectedMax) => {
    const [{ getColorFromValue }] = transformProps(
      renderedRangeChartProps({ metricsLayout, rowSubTotals, colSubTotals }),
    ).metricColorFormatters;
    // `Comparator.None` leaves values outside the scale's [min, max]
    // uncolored and paints its max at full opacity.
    expect(getColorFromValue(1)).toBeDefined();
    expect(getColorFromValue(0.5)).toBeUndefined();
    expect(getColorFromValue(expectedMax)).toEqual('#FF0000FF');
    expect(getColorFromValue(expectedMax + 0.5)).toBeUndefined();
  },
);

test('color scale includes intermediate row subtotals only when row subtotals are on', () => {
  // Two row dimensions, so `region` is a real intermediate subtotal level:
  // A = 1 + 2 = 3, B = 4 + 8 = 12. The S column total and the grand total
  // (both 15) only feed the uncolored Total row and corner.
  const props = (rowSubTotals: boolean) =>
    renderedRangeChartProps(
      {
        metricsLayout: MetricsLayoutEnum.COLUMNS,
        groupbyRows: ['region', 'city'],
        rowSubTotals,
      },
      [
        { region: 'A', city: 'A1', deal_size: 'S', v: 1 },
        { region: 'A', city: 'A2', deal_size: 'S', v: 2 },
        { region: 'B', city: 'B1', deal_size: 'S', v: 4 },
        { region: 'B', city: 'B2', deal_size: 'S', v: 8 },
      ],
    );
  const [off] = transformProps(props(false)).metricColorFormatters;
  expect(off.getColorFromValue(8)).toEqual('#FF0000FF');
  expect(off.getColorFromValue(12)).toBeUndefined();
  const [on] = transformProps(props(true)).metricColorFormatters;
  expect(on.getColorFromValue(12)).toEqual('#FF0000FF');
  expect(on.getColorFromValue(15)).toBeUndefined();
});

test('result aggregation passes the leaf query data through as a single, unsynthesized level', () => {
  const resultChartProps = new ChartProps<QueryFormData>({
    ...chartProps,
    formData: { ...formData, aggregateFunction: 'Median' },
    queriesData: [
      {
        data: [
          { row1: 'a', row2: 'x', col1: 'p', col2: 'q', metric1: 10 },
          { row1: 'a', row2: 'y', col1: 'p', col2: 'q', metric1: 20 },
        ],
        colnames: ['row1', 'row2', 'col1', 'col2', 'metric1'],
        coltypes: [1, 1, 1, 1, 0],
      },
    ],
  });

  const result = transformProps(resultChartProps) as ReturnType<
    typeof transformProps
  >;
  // Passed straight through to PivotTableChart/PivotData, which does the
  // actual per-scope reduction (see react-pivottable/utilities.test.ts).
  expect(result.aggregateFunction).toBe('Median');
  expect(result.data).toHaveLength(1);
  expect(result.data[0].data).toEqual(resultChartProps.queriesData[0].data);
  // transposePivot is true in the shared fixture: rows/columns swap, same
  // as buildQuery.ts's own fullGroupby.
  expect(result.data[0].groupby).toEqual({
    rows: formData.groupbyColumns,
    columns: formData.groupbyRows,
  });
});

test('result aggregation wins over the additive fast path for an additive metric', () => {
  // A SIMPLE SUM metric is additive, which would otherwise take the
  // synthesized-total path. With a result aggregation selected the leaf rows
  // must pass through untouched so Median runs over 10/30, not 10/30/40.
  const additiveResultProps = new ChartProps<QueryFormData>({
    formData: {
      ...formData,
      aggregateFunction: 'Median',
      combineMetric: false,
      transposePivot: false,
      metricsLayout: MetricsLayoutEnum.ROWS,
      groupbyRows: ['store'],
      groupbyColumns: [],
      metrics: [
        {
          expressionType: 'SIMPLE',
          aggregate: 'SUM',
          column: { column_name: 'sales' },
          label: 'SUM(sales)',
        },
      ],
      colTotals: true,
      rowTotals: true,
    },
    width: 800,
    height: 600,
    queriesData: [
      {
        data: [
          { store: 'A', 'SUM(sales)': 10 },
          { store: 'B', 'SUM(sales)': 30 },
        ],
        colnames: ['store', 'SUM(sales)'],
        coltypes: [1, 0],
      },
    ],
    hooks: { setDataMask },
    filterState: { selectedFilters: {} },
    datasource: { verboseMap: {}, columnFormats: {} },
    theme: supersetTheme,
  });

  const result = transformProps(additiveResultProps);
  expect(result.aggregateFunction).toBe('Median');
  expect(result.data).toHaveLength(1);
  expect(result.data[0].data).toEqual(additiveResultProps.queriesData[0].data);
});

test.each([undefined, true, false])(
  'hideEmptyColumns defaults on for saved charts (%s)',
  value => {
    const props = new ChartProps<QueryFormData>({
      ...chartProps,
      formData: {
        ...formData,
        ...(value === undefined ? {} : { hideEmptyColumns: value }),
      },
    });
    expect(transformProps(props)).toHaveProperty(
      'hideEmptyColumns',
      value !== false,
    );
  },
);
