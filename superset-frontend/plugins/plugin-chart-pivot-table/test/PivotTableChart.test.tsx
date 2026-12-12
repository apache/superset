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
import type { ReactElement } from 'react';
import '@testing-library/jest-dom';
import { fireEvent, render, screen } from '@testing-library/react';
import { supersetTheme, ThemeProvider } from '@apache-superset/core/theme';
import {
  ChartProps,
  TimeGranularity,
  type DataRecordValue,
  type QueryFormColumn,
  type QueryFormData,
} from '@superset-ui/core';
import PivotTableChart from '../src/PivotTableChart';
import transformProps from '../src/plugin/transformProps';
import buildGroupbyCombinations from '../src/plugin/utilities';
import {
  MetricsLayoutEnum,
  type PivotTableProps,
  type PivotTableQueryFormData,
  type QueryData,
  ShowValuesAsEnum,
} from '../src/types';

function renderWithTheme(ui: ReactElement) {
  return render(<ThemeProvider theme={supersetTheme}>{ui}</ThemeProvider>);
}

// Wrap a flat array of raw rows as the single full-detail rollup level
// (`data` is now one QueryData entry per rollup level; these tests only ever
// exercise the leaf level, so `groupby` mirrors `groupbyRows`/`groupbyColumns`).
function toQueryData(
  rows: Record<string, unknown>[],
  groupby: QueryData['groupby'],
): QueryData[] {
  return [{ data: rows as QueryData['data'], groupby }];
}

function createProps(
  overrides: Partial<PivotTableProps> = {},
): PivotTableProps {
  return {
    data: [],
    height: 400,
    width: 600,
    margin: 0,
    groupbyRows: [],
    groupbyColumns: [],
    metrics: ['value'],
    tableRenderer: 'Table',
    colOrder: 'key_a_to_z',
    rowOrder: 'key_a_to_z',
    transposePivot: false,
    combineMetric: false,
    rowSubtotalPosition: false,
    colSubtotalPosition: false,
    colTotals: false,
    colSubTotals: false,
    rowTotals: false,
    rowSubTotals: false,
    valueFormat: 'SMART_NUMBER',
    currencyFormat: { symbol: 'USD', symbolPosition: 'prefix' },
    setDataMask: jest.fn(),
    emitCrossFilters: true,
    selectedFilters: {},
    verboseMap: {},
    columnFormats: {},
    currencyFormats: {},
    metricsLayout: MetricsLayoutEnum.COLUMNS,
    metricColorFormatters: [],
    dateFormatters: {},
    legacy_order_by: null,
    order_desc: false,
    timeGrainSqla: TimeGranularity.DAY,
    allowRenderHtml: false,
    ...overrides,
  };
}

test('emits numeric temporal values for drill-to-detail filters on formatted row headers', () => {
  const onContextMenu = jest.fn();
  const timestamp = 1778630400000;
  const props: PivotTableProps = {
    data: toQueryData([{ install_date: String(timestamp), value: 1 }], {
      rows: ['install_date'],
      columns: [],
    }),
    height: 400,
    width: 600,
    margin: 0,
    groupbyRows: ['install_date'],
    groupbyColumns: [],
    metrics: ['value'],
    tableRenderer: 'Table',
    colOrder: 'key_a_to_z',
    rowOrder: 'key_a_to_z',
    transposePivot: false,
    combineMetric: false,
    rowSubtotalPosition: false,
    colSubtotalPosition: false,
    colTotals: false,
    colSubTotals: false,
    rowTotals: false,
    rowSubTotals: false,
    valueFormat: 'SMART_NUMBER',
    currencyFormat: { symbol: 'USD', symbolPosition: 'prefix' },
    setDataMask: jest.fn(),
    emitCrossFilters: true,
    selectedFilters: {},
    verboseMap: {},
    columnFormats: {},
    currencyFormats: {},
    metricsLayout: MetricsLayoutEnum.COLUMNS,
    metricColorFormatters: [],
    dateFormatters: {
      install_date: (value: DataRecordValue) =>
        new Date(Number(value)).toISOString().slice(0, 10),
    },
    legacy_order_by: null,
    order_desc: false,
    onContextMenu,
    timeGrainSqla: TimeGranularity.DAY,
    allowRenderHtml: false,
  };

  renderWithTheme(<PivotTableChart {...props} />);

  const rowHeader = screen.getByText('2026-05-13').closest('th');
  expect(rowHeader).not.toBeNull();
  fireEvent.contextMenu(rowHeader!);

  expect(onContextMenu).toHaveBeenCalledTimes(1);
  const [[, , contextMenuFilters]] = onContextMenu.mock.calls;
  expect(contextMenuFilters?.drillToDetail).toEqual([
    {
      col: 'install_date',
      op: '==',
      val: timestamp,
      formattedVal: '2026-05-13',
      grain: TimeGranularity.DAY,
    },
  ]);
});

test('keeps non-numeric temporal values for drill-to-detail formatted labels', () => {
  const onContextMenu = jest.fn();
  const dateValue = '2024-01-01';
  const props: PivotTableProps = {
    data: toQueryData([{ install_date: dateValue, value: 1 }], {
      rows: ['install_date'],
      columns: [],
    }),
    height: 400,
    width: 600,
    margin: 0,
    groupbyRows: ['install_date'],
    groupbyColumns: [],
    metrics: ['value'],
    tableRenderer: 'Table',
    colOrder: 'key_a_to_z',
    rowOrder: 'key_a_to_z',
    transposePivot: false,
    combineMetric: false,
    rowSubtotalPosition: false,
    colSubtotalPosition: false,
    colTotals: false,
    colSubTotals: false,
    rowTotals: false,
    rowSubTotals: false,
    valueFormat: 'SMART_NUMBER',
    currencyFormat: { symbol: 'USD', symbolPosition: 'prefix' },
    setDataMask: jest.fn(),
    emitCrossFilters: true,
    selectedFilters: {},
    verboseMap: {},
    columnFormats: {},
    currencyFormats: {},
    metricsLayout: MetricsLayoutEnum.COLUMNS,
    metricColorFormatters: [],
    dateFormatters: {
      install_date: (value: DataRecordValue) => String(value),
    },
    legacy_order_by: null,
    order_desc: false,
    onContextMenu,
    timeGrainSqla: TimeGranularity.DAY,
    allowRenderHtml: false,
  };

  renderWithTheme(<PivotTableChart {...props} />);

  const rowHeader = screen.getByText(dateValue).closest('th');
  expect(rowHeader).not.toBeNull();
  fireEvent.contextMenu(rowHeader!);

  expect(onContextMenu).toHaveBeenCalledTimes(1);
  const [[, , contextMenuFilters]] = onContextMenu.mock.calls;
  expect(contextMenuFilters?.drillToDetail).toEqual([
    {
      col: 'install_date',
      op: '==',
      val: dateValue,
      formattedVal: dateValue,
      grain: TimeGranularity.DAY,
    },
  ]);
});

test('keeps non-formatted drill-to-detail values as strings', () => {
  const onContextMenu = jest.fn();
  const props = createProps({
    data: toQueryData([{ country: 'US', value: 1 }], {
      rows: ['country'],
      columns: [],
    }),
    groupbyRows: ['country'],
    onContextMenu,
  });

  renderWithTheme(<PivotTableChart {...props} />);

  const rowHeader = screen.getByText('US').closest('th');
  expect(rowHeader).not.toBeNull();
  fireEvent.contextMenu(rowHeader!);

  expect(onContextMenu).toHaveBeenCalledTimes(1);
  const [[, , contextMenuFilters]] = onContextMenu.mock.calls;
  expect(contextMenuFilters?.drillToDetail).toEqual([
    {
      col: 'country',
      op: '==',
      val: 'US',
      formattedVal: 'US',
      grain: undefined,
    },
  ]);
});

test('emits numeric temporal values for cross-filters on formatted row headers', () => {
  const setDataMask = jest.fn();
  const timestamp = 1777248000000;
  const props: PivotTableProps = {
    data: toQueryData([{ install_date: String(timestamp), value: 1 }], {
      rows: ['install_date'],
      columns: [],
    }),
    height: 400,
    width: 600,
    margin: 0,
    groupbyRows: ['install_date'],
    groupbyColumns: [],
    metrics: ['value'],
    tableRenderer: 'Table',
    colOrder: 'key_a_to_z',
    rowOrder: 'key_a_to_z',
    transposePivot: false,
    combineMetric: false,
    rowSubtotalPosition: false,
    colSubtotalPosition: false,
    colTotals: false,
    colSubTotals: false,
    rowTotals: false,
    rowSubTotals: false,
    valueFormat: 'SMART_NUMBER',
    currencyFormat: { symbol: 'USD', symbolPosition: 'prefix' },
    setDataMask,
    emitCrossFilters: true,
    selectedFilters: {},
    verboseMap: {},
    columnFormats: {},
    currencyFormats: {},
    metricsLayout: MetricsLayoutEnum.COLUMNS,
    metricColorFormatters: [],
    dateFormatters: {
      install_date: (value: DataRecordValue) =>
        new Date(Number(value)).toISOString().slice(0, 10),
    },
    legacy_order_by: null,
    order_desc: false,
    timeGrainSqla: TimeGranularity.DAY,
    allowRenderHtml: false,
  };

  renderWithTheme(<PivotTableChart {...props} />);

  const rowHeader = screen.getByText('2026-04-27').closest('th');
  expect(rowHeader).not.toBeNull();
  fireEvent.click(rowHeader!);

  expect(setDataMask).toHaveBeenCalledWith(
    expect.objectContaining({
      extraFormData: {
        filters: [
          {
            col: 'install_date',
            op: 'IN',
            val: [timestamp],
          },
        ],
      },
    }),
  );
});

test('keeps non-numeric temporal values for cross-filters on formatted row headers', () => {
  const setDataMask = jest.fn();
  const dateValue = '2024-01-01';
  const props = createProps({
    data: toQueryData([{ install_date: dateValue, value: 1 }], {
      rows: ['install_date'],
      columns: [],
    }),
    groupbyRows: ['install_date'],
    setDataMask,
    dateFormatters: {
      install_date: (value: DataRecordValue) => String(value),
    },
  });

  renderWithTheme(<PivotTableChart {...props} />);

  const rowHeader = screen.getByText(dateValue).closest('th');
  expect(rowHeader).not.toBeNull();
  fireEvent.click(rowHeader!);

  expect(setDataMask).toHaveBeenCalledWith(
    expect.objectContaining({
      extraFormData: {
        filters: [
          {
            col: 'install_date',
            op: 'IN',
            val: [dateValue],
          },
        ],
      },
    }),
  );
});

test('emits drill filters from formatted column headers', () => {
  const onContextMenu = jest.fn();
  const timestamp = 1778630400000;
  const adhocColumn: QueryFormColumn = {
    label: 'Install date expression',
    sqlExpression: 'install_date',
    expressionType: 'SQL',
  };
  const props = createProps({
    data: toQueryData(
      [{ 'Install date expression': String(timestamp), value: 1 }],
      { rows: [], columns: [adhocColumn] },
    ),
    groupbyColumns: [adhocColumn],
    dateFormatters: {
      'Install date expression': (value: DataRecordValue) =>
        new Date(Number(value)).toISOString().slice(0, 10),
    },
    onContextMenu,
  });

  renderWithTheme(<PivotTableChart {...props} />);

  const columnHeader = screen.getByText('2026-05-13').closest('th');
  expect(columnHeader).not.toBeNull();
  fireEvent.contextMenu(columnHeader!);

  expect(onContextMenu).toHaveBeenCalledTimes(1);
  const [[, , contextMenuFilters]] = onContextMenu.mock.calls;
  expect(contextMenuFilters?.drillToDetail).toEqual([
    {
      col: 'Install date expression',
      op: '==',
      val: timestamp,
      formattedVal: '2026-05-13',
      grain: TimeGranularity.DAY,
    },
  ]);
  expect(contextMenuFilters?.crossFilter?.dataMask.extraFormData).toEqual({
    filters: [
      {
        col: adhocColumn,
        op: 'IN',
        val: [timestamp],
      },
    ],
  });
});

test('forwards the result aggregation so a Median grand total is computed from the store values', () => {
  const props = createProps({
    data: toQueryData(
      [
        { store: 'A', value: 10 },
        { store: 'B', value: 30 },
      ],
      { rows: ['store'], columns: [] },
    ),
    groupbyRows: ['store'],
    aggregateFunction: 'Median',
    rowTotals: true,
    colTotals: true,
  });

  const { container } = renderWithTheme(<PivotTableChart {...props} />);

  const grandTotal = container.querySelector('.pvtGrandTotal');
  expect(grandTotal).not.toBeNull();
  expect(grandTotal?.textContent).toMatch(/^\$\s?20(\.0+)?$/);
});

// Fill every rollup level the generator requests with a value per dimension
// member, as the query would, so the renderer sees exactly those levels.
function toLevelData(
  levels: QueryData['groupby'][],
  metrics: string[],
): QueryData[] {
  return levels.map(groupby => {
    const dims = [...groupby.rows, ...groupby.columns] as string[];
    let records: Record<string, unknown>[] = [{}];
    dims.forEach(dim => {
      records = records.flatMap(record =>
        ['a', 'b'].map(member => ({ ...record, [dim]: member })),
      );
    });
    return {
      groupby,
      data: records.map((record, i) => ({
        ...record,
        ...Object.fromEntries(metrics.map(metric => [metric, i + 1])),
      })) as QueryData['data'],
    };
  });
}

test.each([
  [
    MetricsLayoutEnum.ROWS,
    ShowValuesAsEnum.PERCENT_OF_ROW,
    'rowSubTotals',
    false,
  ],
  [
    MetricsLayoutEnum.ROWS,
    ShowValuesAsEnum.PERCENT_OF_ROW,
    'rowSubTotals',
    true,
  ],
  [
    MetricsLayoutEnum.COLUMNS,
    ShowValuesAsEnum.PERCENT_OF_COLUMN,
    'colSubTotals',
    false,
  ],
  [
    MetricsLayoutEnum.COLUMNS,
    ShowValuesAsEnum.PERCENT_OF_COLUMN,
    'colSubTotals',
    true,
  ],
])(
  'renders combined metrics (%s, %s) with only %s (transposed: %s) without throwing',
  (metricsLayout, showValuesAs, subtotalToggle, transposePivot) => {
    const metrics = ['m1', 'm2'];
    const options = {
      groupbyRows: ['r1'],
      groupbyColumns: ['c1'],
      metrics,
      metricsLayout,
      showValuesAs,
      transposePivot,
      combineMetric: true,
      [subtotalToggle]: true,
    };
    const levels = buildGroupbyCombinations(
      options as unknown as PivotTableQueryFormData,
    );

    expect(() =>
      renderWithTheme(
        <PivotTableChart
          {...createProps({
            ...options,
            data: toLevelData(levels, metrics),
          })}
        />,
      ),
    ).not.toThrow();
    expect(screen.getAllByText('m1').length).toBeGreaterThan(0);
  },
);

test.each(
  [undefined, true, false].flatMap(hideEmptyColumns =>
    [false, true].map(combineMetric => ({ hideEmptyColumns, combineMetric })),
  ),
)(
  'all-null metric columns use the compatibility default ($hideEmptyColumns, combine=$combineMetric)',
  ({ hideEmptyColumns, combineMetric }) => {
    const props = createProps({
      groupbyRows: ['year'],
      groupbyColumns: ['product'],
      metrics: ['limited', 'all'],
      aggregateFunction: 'Sum',
      combineMetric,
      ...(hideEmptyColumns === undefined ? {} : { hideEmptyColumns }),
      data: toQueryData(
        [
          { year: '2024', product: 'A', limited: 10, all: 20 },
          { year: '2024', product: 'B', limited: null, all: 30 },
          { year: '2025', product: 'A', limited: 15, all: 25 },
          { year: '2025', product: 'B', limited: null, all: 35 },
        ],
        { rows: ['year'], columns: ['product'] },
      ),
    });
    const { container } = renderWithTheme(<PivotTableChart {...props} />);
    const productHeaders = Array.from(
      container.querySelectorAll('th.pvtColLabel'),
    ).map(node => node.textContent);
    expect(productHeaders.filter(label => label === 'A')).toHaveLength(
      combineMetric ? 1 : 2,
    );
    expect(productHeaders.filter(label => label === 'B')).toHaveLength(
      combineMetric || hideEmptyColumns !== false ? 1 : 2,
    );
    expect(container.querySelectorAll('td.pvtVal')).toHaveLength(
      hideEmptyColumns === false ? 8 : 6,
    );
  },
);

test('zero-valued metric columns remain visible with the compatibility default', () => {
  const props = createProps({
    groupbyRows: ['year'],
    groupbyColumns: ['product'],
    metrics: ['limited', 'all'],
    data: toQueryData([{ year: '2024', product: 'B', limited: 0, all: 30 }], {
      rows: ['year'],
      columns: ['product'],
    }),
  });
  const { container } = renderWithTheme(<PivotTableChart {...props} />);
  const labels = Array.from(container.querySelectorAll('th.pvtColLabel')).map(
    node => node.textContent,
  );
  expect(labels.filter(label => label === 'B')).toHaveLength(2);
  expect(screen.getByText('$ 0')).toBeInTheDocument();
});

test.each([MetricsLayoutEnum.ROWS, MetricsLayoutEnum.COLUMNS])(
  'conditional formatting shades every rendered subtotal cell (metrics on %s)',
  metricsLayout => {
    const chartProps = new ChartProps<QueryFormData>({
      formData: {
        groupbyRows: ['region', 'city'],
        groupbyColumns: ['deal_size'],
        metrics: [
          {
            expressionType: 'SIMPLE',
            aggregate: 'SUM',
            column: { column_name: 'v' },
            label: 'v',
          },
        ],
        metricsLayout,
        tableRenderer: 'Table With Subtotal',
        colOrder: 'key_a_to_z',
        rowOrder: 'key_a_to_z',
        rowSubTotals: true,
        colSubTotals: true,
        rowTotals: true,
        colTotals: true,
        valueFormat: ',d',
        conditionalFormatting: [
          { colorScheme: '#FF0000', column: 'v', operator: 'None' },
        ],
      } as unknown as QueryFormData,
      width: 800,
      height: 600,
      queriesData: [
        {
          data: [
            { region: 'A', city: 'A1', deal_size: 'S', v: 1 },
            { region: 'A', city: 'A2', deal_size: 'L', v: 2 },
            { region: 'B', city: 'B1', deal_size: 'S', v: 4 },
            { region: 'B', city: 'B2', deal_size: 'L', v: 8 },
          ],
          colnames: ['region', 'city', 'deal_size', 'v'],
          coltypes: [1, 1, 1, 0],
        },
      ],
      hooks: { setDataMask: jest.fn() },
      filterState: { selectedFilters: {} },
      datasource: { verboseMap: {}, columnFormats: {} },
      theme: supersetTheme,
    });
    const { container } = renderWithTheme(
      <PivotTableChart
        {...(transformProps(chartProps) as unknown as PivotTableProps)}
      />,
    );
    const valueCells = Array.from(
      container.querySelectorAll<HTMLElement>('td.pvtVal'),
    ).filter(cell => cell.textContent !== '');
    expect(valueCells.length).toBeGreaterThan(4);
    // Leaf and subtotal cells alike get a shade; none falls outside the scale.
    valueCells.forEach(cell => {
      expect(cell.style.backgroundColor).not.toBe('');
    });
    // The uncolored totals never enter the scale, so they stay unshaded.
    container.querySelectorAll<HTMLElement>('td.pvtTotal').forEach(cell => {
      expect(cell.style.backgroundColor).toBe('');
    });
  },
);
