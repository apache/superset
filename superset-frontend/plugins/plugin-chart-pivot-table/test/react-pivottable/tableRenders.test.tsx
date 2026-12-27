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
import { getTimeFormatter } from '@superset-ui/core';
import { MetricsLayoutEnum } from '../../src/types';
import { FormattingIcon, IconFormatters } from '@superset-ui/chart-controls';
import {
  TableRenderer,
  getCellIcons,
} from '../../src/react-pivottable/TableRenderers';
import {
  aggregatorTemplates,
  groupingValueSort,
  PivotData,
} from '../../src/react-pivottable/utilities';

jest.mock(
  'react-icons/fa',
  () => ({
    FaSort: () => <span data-testid="sort-icon" />,
    FaSortDown: () => <span data-testid="sort-desc-icon" />,
    FaSortUp: () => <span data-testid="sort-asc-icon" />,
  }),
  { virtual: true },
);

/**
 * A minimal aggregatorsFactory that mirrors the production one.
 * PivotData's constructor calls `aggregatorsFactory(defaultFormatter)`
 * to obtain a map of aggregator constructors keyed by name.
 * The `formatter` argument is ignored here because the tests only
 * care about rendering output, not number formatting precision.
 */
const aggregatorsFactory = () => ({
  Count: aggregatorTemplates.count(),
  Sum: aggregatorTemplates.sum(),
});

const SAMPLE_DATA = [
  { color: 'blue', shape: 'circle', value: 10 },
  { color: 'blue', shape: 'square', value: 20 },
  { color: 'red', shape: 'circle', value: 30 },
  { color: 'red', shape: 'square', value: 40 },
];

/**
 * Pre-aggregated, per-level data matching the multi-query contract: every record
 * is tagged with the rollup level (rows/columns) that produced it, and the
 * database has already computed each value. PivotData places these verbatim.
 * Here `value` is a count, so leaf cells are 1, row/col totals are 2, grand
 * total is 4.
 */
const TAGGED_COUNT_DATA = [
  // leaf cells (full detail)
  {
    color: 'blue',
    shape: 'circle',
    value: 1,
    __rows: ['color'],
    __columns: ['shape'],
  },
  {
    color: 'blue',
    shape: 'square',
    value: 1,
    __rows: ['color'],
    __columns: ['shape'],
  },
  {
    color: 'red',
    shape: 'circle',
    value: 1,
    __rows: ['color'],
    __columns: ['shape'],
  },
  {
    color: 'red',
    shape: 'square',
    value: 1,
    __rows: ['color'],
    __columns: ['shape'],
  },
  // row totals (per color, across shapes)
  { color: 'blue', value: 2, __rows: ['color'], __columns: [] },
  { color: 'red', value: 2, __rows: ['color'], __columns: [] },
  // col totals (per shape, across colors)
  { shape: 'circle', value: 2, __rows: [], __columns: ['shape'] },
  { shape: 'square', value: 2, __rows: [], __columns: ['shape'] },
  // grand total
  { value: 4, __rows: [], __columns: [] },
];

function renderWithTheme(ui: ReactElement) {
  return render(<ThemeProvider theme={supersetTheme}>{ui}</ThemeProvider>);
}

function buildDefaultProps(overrides: Record<string, unknown> = {}) {
  return {
    data: SAMPLE_DATA,
    rows: ['color'] as string[],
    cols: ['shape'] as string[],
    aggregatorName: 'Count',
    vals: [] as string[],
    aggregatorsFactory,
    tableOptions: {},
    onContextMenu: jest.fn(),
    ...overrides,
  };
}

test('TableRenderer renders a table element with the pvtTable class', () => {
  const props = buildDefaultProps();
  renderWithTheme(<TableRenderer {...props} />);

  const table = screen.getByRole('grid');
  expect(table).toBeInTheDocument();
  expect(table).toHaveClass('pvtTable');
});

test('TableRenderer renders column headers from pivot data', () => {
  const props = buildDefaultProps();
  renderWithTheme(<TableRenderer {...props} />);

  // The column attribute values ("circle" and "square") should appear as
  // column headers in the rendered table.
  expect(screen.getByText('circle')).toBeInTheDocument();
  expect(screen.getByText('square')).toBeInTheDocument();
});

test('TableRenderer renders row headers from pivot data', () => {
  const props = buildDefaultProps();
  renderWithTheme(<TableRenderer {...props} />);

  // The row attribute values ("blue" and "red") should appear as
  // row headers in the rendered table.
  expect(screen.getByText('blue')).toBeInTheDocument();
  expect(screen.getByText('red')).toBeInTheDocument();
});

test('TableRenderer renders aggregated cell values', () => {
  const props = buildDefaultProps({
    data: TAGGED_COUNT_DATA,
    vals: ['value'],
  });
  renderWithTheme(<TableRenderer {...props} />);

  // Each leaf cell (row x col intersection) holds the DB-computed value "1".
  const cells = screen.getAllByRole('gridcell');
  const cellTexts = cells.map(cell => cell.textContent);

  // There should be a "1" leaf cell for each of the four intersections
  // (blue+circle, blue+square, red+circle, red+square). The default formatter
  // renders with two decimals in this test (production applies the metric's
  // own format).
  const onesCount = cellTexts.filter(text => text === '1.00').length;
  expect(onesCount).toBeGreaterThanOrEqual(4);
});

test('TableRenderer renders row totals when rowTotals is enabled', () => {
  const props = buildDefaultProps({
    data: TAGGED_COUNT_DATA,
    vals: ['value'],
    tableOptions: { rowTotals: true, colTotals: true },
  });
  renderWithTheme(<TableRenderer {...props} />);

  // Row totals column should show the DB-computed "2" for each color (blue has
  // 2 records, red has 2 records).
  const totalCells = screen
    .getAllByRole('gridcell')
    .filter(cell => cell.classList.contains('pvtTotal'));
  expect(totalCells.length).toBeGreaterThan(0);

  const totalValues = totalCells.map(cell => cell.textContent);
  expect(totalValues).toContain('2.00');
});

test('TableRenderer renders col totals row when colTotals is enabled', () => {
  const props = buildDefaultProps({
    tableOptions: { rowTotals: true, colTotals: true },
  });
  renderWithTheme(<TableRenderer {...props} />);

  // The totals row should have cells with class pvtRowTotal.
  const rowTotalCells = screen
    .getAllByRole('gridcell')
    .filter(cell => cell.classList.contains('pvtRowTotal'));
  expect(rowTotalCells.length).toBeGreaterThan(0);
});

test('TableRenderer renders grand total when both totals are enabled', () => {
  const props = buildDefaultProps({
    data: TAGGED_COUNT_DATA,
    vals: ['value'],
    tableOptions: { rowTotals: true, colTotals: true },
  });
  renderWithTheme(<TableRenderer {...props} />);

  // The grand total cell shows the DB-computed "4" (total record count).
  const grandTotalCells = screen
    .getAllByRole('gridcell')
    .filter(cell => cell.classList.contains('pvtGrandTotal'));
  expect(grandTotalCells.length).toBe(1);
  expect(grandTotalCells[0]).toHaveTextContent('4');
});

/**
 * Metric-collapse totals: when the metric pseudo-dimension is the only thing on
 * an axis (here columns), the opposite "Total" axis and the grand-total corner
 * must still show values rather than null, because no rollup level produces an
 * empty key on the metric axis. Records carry `__metricKey` so PivotData can
 * mirror the value into rowTotals / allTotal. (Regression guard for the gap that
 * in-app verification surfaced: a null right-hand "Total" column.)
 *
 * This fixture uses a single metric ("m1") throughout, so every record
 * mirrored into a shared total slot agrees on the metric -- the case this
 * guards is "no data at all reaches the slot", not a metric mismatch. See
 * `TAGGED_MULTI_METRIC_ON_COLUMNS` below for the genuinely-mixed-metric case,
 * where the same slot receiving two different metrics' records correctly
 * blanks instead of picking one.
 */
const TAGGED_METRIC_ON_COLUMNS = [
  // leaf cells: rows = [color], columns = [Metric] (metric on the column axis)
  {
    color: 'blue',
    Metric: 'm1',
    value: 10,
    __rows: ['color'],
    __columns: ['Metric'],
    __metricKey: 'Metric',
  },
  {
    color: 'red',
    Metric: 'm1',
    value: 20,
    __rows: ['color'],
    __columns: ['Metric'],
    __metricKey: 'Metric',
  },
  // grand total level: rows = [], columns = [Metric]
  {
    Metric: 'm1',
    value: 30,
    __rows: [],
    __columns: ['Metric'],
    __metricKey: 'Metric',
  },
];

test('TableRenderer fills metric-collapse totals (no null Total column/corner)', () => {
  const props = buildDefaultProps({
    data: TAGGED_METRIC_ON_COLUMNS,
    rows: ['color'],
    cols: ['Metric'],
    vals: ['value'],
    tableOptions: { rowTotals: true, colTotals: true },
  });
  renderWithTheme(<TableRenderer {...props} />);

  // Right-hand "Total" column (rowTotals) shows the per-row collapsed values...
  const rowTotalTexts = screen
    .getAllByRole('gridcell')
    .filter(cell => cell.classList.contains('pvtTotal'))
    .map(cell => cell.textContent);
  expect(rowTotalTexts).toContain('10.00');
  expect(rowTotalTexts).toContain('20.00');
  expect(rowTotalTexts).not.toContain('null');

  // ...and the grand-total corner shows the collapsed grand total (not null).
  const grandTotalCells = screen
    .getAllByRole('gridcell')
    .filter(cell => cell.classList.contains('pvtGrandTotal'));
  expect(grandTotalCells.length).toBe(1);
  expect(grandTotalCells[0]).toHaveTextContent('30.00');
});

test('TableRenderer handles empty data gracefully', () => {
  const props = buildDefaultProps({ data: [] });
  renderWithTheme(<TableRenderer {...props} />);

  // The table should still render without crashing, just with no data rows.
  const table = screen.getByRole('grid');
  expect(table).toBeInTheDocument();

  // With empty data, there are no regular value cells (pvtVal).
  const valueCells = document.querySelectorAll('.pvtVal');
  expect(valueCells).toHaveLength(0);

  // No row headers should be present.
  const rowLabels = document.querySelectorAll('.pvtRowLabel');
  expect(rowLabels).toHaveLength(0);
});

test('TableRenderer handles data with no rows dimension', () => {
  const props = buildDefaultProps({
    rows: [],
    cols: ['color'],
  });
  renderWithTheme(<TableRenderer {...props} />);

  const table = screen.getByRole('grid');
  expect(table).toBeInTheDocument();

  // Column headers should still render.
  expect(screen.getByText('blue')).toBeInTheDocument();
  expect(screen.getByText('red')).toBeInTheDocument();
});

test('TableRenderer handles data with no cols dimension', () => {
  const props = buildDefaultProps({
    rows: ['color'],
    cols: [],
  });
  renderWithTheme(<TableRenderer {...props} />);

  const table = screen.getByRole('grid');
  expect(table).toBeInTheDocument();

  // Row headers should still render.
  expect(screen.getByText('blue')).toBeInTheDocument();
  expect(screen.getByText('red')).toBeInTheDocument();
});

test('TableRenderer renders with Sum aggregator', () => {
  const props = buildDefaultProps({
    aggregatorName: 'Sum',
    vals: ['value'],
  });
  renderWithTheme(<TableRenderer {...props} />);

  const cells = screen.getAllByRole('gridcell');
  const cellTexts = cells.map(cell => cell.textContent);

  // Sum of value for blue+circle=10, blue+square=20, red+circle=30,
  // red+square=40. Check that at least some of these appear.
  expect(cellTexts.some(text => text?.includes('10'))).toBe(true);
  expect(cellTexts.some(text => text?.includes('40'))).toBe(true);
});

test('TableRenderer applies namesMapping to header labels', () => {
  const props = buildDefaultProps({
    namesMapping: { blue: 'Blue Color', red: 'Red Color' },
  });
  renderWithTheme(<TableRenderer {...props} />);

  expect(screen.getByText('Blue Color')).toBeInTheDocument();
  expect(screen.getByText('Red Color')).toBeInTheDocument();
});

test('TableRenderer renders the row attribute label in the header', () => {
  const props = buildDefaultProps();
  renderWithTheme(<TableRenderer {...props} />);

  // The row attribute name "color" should appear as an axis label.
  const axisLabels = document.querySelectorAll('.pvtAxisLabel');
  const axisLabelTexts = Array.from(axisLabels).map(el => el.textContent);
  expect(axisLabelTexts).toContain('color');
});

test('TableRenderer renders the column attribute label in the header', () => {
  const props = buildDefaultProps();
  renderWithTheme(<TableRenderer {...props} />);

  // The column attribute name "shape" should appear as an axis label.
  const axisLabels = document.querySelectorAll('.pvtAxisLabel');
  const axisLabelTexts = Array.from(axisLabels).map(el => el.textContent);
  expect(axisLabelTexts).toContain('shape');
});

test('TableRenderer calls onContextMenu callback', () => {
  const onContextMenu = jest.fn();
  const props = buildDefaultProps({
    onContextMenu,
    tableOptions: { highlightHeaderCellsOnHover: true },
  });
  renderWithTheme(<TableRenderer {...props} />);

  // The column attribute value "circle" is rendered inside a header <th> whose
  // onContextMenu handler calls the callback.
  const columnHeaderCell = screen.getByText('circle').closest('th');
  expect(columnHeaderCell).not.toBeNull();
  fireEvent.contextMenu(columnHeaderCell!);

  expect(onContextMenu).toHaveBeenCalledTimes(1);
  const [[, colKey, rowKey, filters]] = onContextMenu.mock.calls;
  expect(colKey).toEqual(['circle']);
  expect(rowKey).toBeUndefined();
  expect(filters).toEqual({ shape: 'circle' });
});

test('TableRenderer renders with multiple row dimensions', () => {
  const multiRowData = [
    { country: 'US', city: 'NYC', value: 10 },
    { country: 'US', city: 'LA', value: 20 },
    { country: 'UK', city: 'London', value: 30 },
  ];

  const props = buildDefaultProps({
    data: multiRowData,
    rows: ['country', 'city'],
    cols: [],
  });
  renderWithTheme(<TableRenderer {...props} />);

  const table = screen.getByRole('grid');
  expect(table).toBeInTheDocument();

  expect(screen.getByText('US')).toBeInTheDocument();
  expect(screen.getByText('UK')).toBeInTheDocument();
  expect(screen.getByText('NYC')).toBeInTheDocument();
  expect(screen.getByText('LA')).toBeInTheDocument();
  expect(screen.getByText('London')).toBeInTheDocument();
});

test('TableRenderer renders with multiple column dimensions', () => {
  const multiColData = [
    { year: '2023', quarter: 'Q1', metric: 5 },
    { year: '2023', quarter: 'Q2', metric: 10 },
    { year: '2024', quarter: 'Q1', metric: 15 },
  ];

  const props = buildDefaultProps({
    data: multiColData,
    rows: [],
    cols: ['year', 'quarter'],
  });
  renderWithTheme(<TableRenderer {...props} />);

  const table = screen.getByRole('grid');
  expect(table).toBeInTheDocument();

  expect(screen.getByText('2023')).toBeInTheDocument();
  expect(screen.getByText('2024')).toBeInTheDocument();
  // Q1 appears under both 2023 and 2024, so use getAllByText.
  expect(screen.getAllByText('Q1').length).toBeGreaterThanOrEqual(2);
  expect(screen.getByText('Q2')).toBeInTheDocument();
});

test('TableRenderer invokes clickRowHeaderCallback as a grand total click when the merged row-attribute name cell is clicked', () => {
  const clickRowHeaderCallback = jest.fn();
  const props = buildDefaultProps({
    tableOptions: { clickRowHeaderCallback },
  });
  renderWithTheme(<TableRenderer {...props} />);

  // With one row attribute and one column attribute, the row-attribute name
  // cell absorbs the removed blank pvtTotalLabel spacer's click contract (see
  // mergeTotalLabel in TableRenderers.tsx), so clicking it should invoke
  // clickRowHeaderCallback with isGrandTotal=true, same as the old spacer.
  const rowAttrNameCell = screen.getByText('color').closest('th');
  expect(rowAttrNameCell).not.toBeNull();
  fireEvent.click(rowAttrNameCell!);

  expect(clickRowHeaderCallback).toHaveBeenCalledTimes(1);
  const [[, , , , isSubtotal, isGrandTotal]] =
    clickRowHeaderCallback.mock.calls;
  expect(isSubtotal).toBe(false);
  expect(isGrandTotal).toBe(true);
});

test('TableRenderer renders value cells with the pvtVal class', () => {
  const props = buildDefaultProps();
  renderWithTheme(<TableRenderer {...props} />);

  const valueCells = document.querySelectorAll('.pvtVal');
  // 2 rows x 2 cols = 4 value cells
  expect(valueCells.length).toBe(4);
});

test('TableRenderer coerces numeric timestamp strings to numbers for column header date formatters', () => {
  const dateFormatter = jest.fn((val: unknown) => `col:${String(val)}`);
  const data = [
    { shape: '1700000000000', color: 'blue', value: 1 },
    { shape: 'square', color: 'blue', value: 2 },
  ];
  const props = buildDefaultProps({
    data,
    rows: ['color'],
    cols: ['shape'],
    tableOptions: { dateFormatters: { shape: dateFormatter } },
  });
  renderWithTheme(<TableRenderer {...props} />);

  // Numeric string should be coerced to a Number before being passed to the
  // date formatter; plain (non-numeric) strings should pass through verbatim.
  expect(dateFormatter).toHaveBeenCalledWith(1700000000000);
  expect(dateFormatter).toHaveBeenCalledWith('square');

  expect(screen.getByText('col:1700000000000')).toBeInTheDocument();
  expect(screen.getByText('col:square')).toBeInTheDocument();
});

type TestData = {
  [key: string]: number | string | null;
};

const createMockAggregator =
  (data: TestData) =>
  (key: string[], _context: never[]): unknown => {
    const keyStr = key.join('|');
    return data[keyStr] ?? null;
  };

test('should sort flat keys in ascending order', () => {
  const keys: string[][] = [['A'], ['C'], ['B']];
  const data = {
    A: 30,
    B: 10,
    C: 20,
  };

  groupingValueSort(keys, createMockAggregator(data), false, true);

  expect(keys).toEqual([['B'], ['C'], ['A']]);
});

test('should sort flat keys in descending order', () => {
  const keys: string[][] = [['A'], ['C'], ['B']];
  const data = {
    A: 30,
    B: 10,
    C: 20,
  };

  groupingValueSort(keys, createMockAggregator(data), false, false);

  expect(keys).toEqual([['A'], ['C'], ['B']]);
});

test('should place subtotal at top when top=true and ascending', () => {
  const keys: string[][] = [
    ['Region', 'City1'],
    ['Region'],
    ['Region', 'City2'],
  ];
  const data = {
    Region: 150,
    'Region|City1': 100,
    'Region|City2': 50,
  };

  groupingValueSort(keys, createMockAggregator(data), true, true);

  expect(keys[0]).toEqual(['Region']);
  expect(keys[1]).toEqual(['Region', 'City2']);
  expect(keys[2]).toEqual(['Region', 'City1']);
});

test('should place subtotal at bottom when top=false and descending', () => {
  const keys: string[][] = [
    ['Region', 'City1'],
    ['Region'],
    ['Region', 'City2'],
  ];
  const data = {
    'Region|City1': 100,
    'Region|City2': 50,
    Region: 150,
  };

  groupingValueSort(keys, createMockAggregator(data), false, false);

  expect(keys[0]).toEqual(['Region', 'City1']);
  expect(keys[1]).toEqual(['Region', 'City2']);
  expect(keys[2]).toEqual(['Region']);
});

test('should use alphabetical order for terminals with equal values', () => {
  const keys: string[][] = [
    ['Group', 'Apple'],
    ['Group', 'Banana'],
    ['Group', 'Cherry'],
  ];
  const data = {
    'Group|Apple': 50,
    'Group|Banana': 50,
    'Group|Cherry': 50,
  };

  groupingValueSort(keys, createMockAggregator(data), false, true);

  expect(keys).toEqual([
    ['Group', 'Apple'],
    ['Group', 'Banana'],
    ['Group', 'Cherry'],
  ]);
});

test('should handle null values gracefully', () => {
  const keys: string[][] = [['A'], ['B'], ['C']];
  const data = {
    A: 100,
    B: null,
    C: 50,
  };

  groupingValueSort(keys, createMockAggregator(data), false, true);
  expect(keys).toEqual([['B'], ['C'], ['A']]);
});

test('should handle string numbers', () => {
  const keys: string[][] = [['A'], ['B'], ['C']];
  const data = {
    A: '100',
    B: '50',
    C: '200',
  };

  groupingValueSort(keys, createMockAggregator(data), false, false);
  expect(keys).toEqual([['C'], ['A'], ['B']]);
});

test('should handle NaN values', () => {
  const keys: string[][] = [['A'], ['B'], ['C']];
  const data = {
    A: 100,
    B: NaN,
    C: 50,
  };

  groupingValueSort(keys, createMockAggregator(data), false, true);
  expect(keys).toEqual([['B'], ['C'], ['A']]);
});

test('should handle single key', () => {
  const keys: string[][] = [['OnlyKey']];
  const data = { OnlyKey: 42 };

  groupingValueSort(keys, createMockAggregator(data), false, true);
  expect(keys).toEqual([['OnlyKey']]);
});

test('should handle empty keys array', () => {
  const keys: string[][] = [];
  const data = {};

  groupingValueSort(keys, createMockAggregator(data), false, true);
  expect(keys).toEqual([]);
});

test('should handle product categories with subcategories', () => {
  const keys: string[][] = [
    ['Electronics'],
    ['Electronics', 'Phones'],
    ['Electronics', 'Phones', 'iPhone'],
    ['Electronics', 'Phones', 'Samsung'],
    ['Electronics', 'Laptops'],
    ['Electronics', 'Laptops', 'MacBook'],
    ['Clothing'],
    ['Clothing', 'Shirts'],
    ['Clothing', 'Shirts', 'T-Shirt'],
    ['Clothing', 'Pants'],
    ['Clothing', 'Pants', 'Jeans'],
  ];
  const data = {
    Electronics: 2100,
    'Electronics|Phones': 900,
    'Electronics|Phones|iPhone': 500,
    'Electronics|Phones|Samsung': 400,
    'Electronics|Laptops': 1200,
    'Electronics|Laptops|MacBook': 1200,
    Clothing: 2550,
    'Clothing|Shirts': 1400,
    'Clothing|Shirts|T-Shirt': 1400,
    'Clothing|Pants': 1150,
    'Clothing|Pants|Jeans': 1150,
  };

  groupingValueSort(keys, createMockAggregator(data), true, true);

  expect(keys[0]).toEqual(['Electronics']);
  expect(keys[1]).toEqual(['Electronics', 'Phones']);
  expect(keys[2]).toEqual(['Electronics', 'Phones', 'Samsung']);
  expect(keys[3]).toEqual(['Electronics', 'Phones', 'iPhone']);
  expect(keys[4]).toEqual(['Electronics', 'Laptops']);
  expect(keys[5]).toEqual(['Electronics', 'Laptops', 'MacBook']);
  expect(keys[6]).toEqual(['Clothing']);
  expect(keys[7]).toEqual(['Clothing', 'Pants']);
  expect(keys[8]).toEqual(['Clothing', 'Pants', 'Jeans']);
  expect(keys[9]).toEqual(['Clothing', 'Shirts']);
  expect(keys[10]).toEqual(['Clothing', 'Shirts', 'T-Shirt']);
});

test('TableRenderer coerces numeric timestamp strings to numbers for row header date formatters', () => {
  const dateFormatter = jest.fn((val: unknown) => `row:${String(val)}`);
  const data = [
    { color: '1700000000000', shape: 'circle', value: 1 },
    { color: 'red', shape: 'circle', value: 2 },
  ];
  const props = buildDefaultProps({
    data,
    rows: ['color'],
    cols: ['shape'],
    tableOptions: { dateFormatters: { color: dateFormatter } },
  });
  renderWithTheme(<TableRenderer {...props} />);

  // Row-header path mirrors the column path: numeric strings coerce to
  // Number, non-numeric strings pass through verbatim.
  expect(dateFormatter).toHaveBeenCalledWith(1700000000000);
  expect(dateFormatter).toHaveBeenCalledWith('red');

  expect(screen.getByText('row:1700000000000')).toBeInTheDocument();
  expect(screen.getByText('row:red')).toBeInTheDocument();
});

test('TableRenderer passes four-digit year strings through to column header date formatters uncoerced', () => {
  const data = [
    { shape: '2017', color: 'blue', value: 1 },
    { shape: '1700000000000', color: 'blue', value: 2 },
  ];
  const props = buildDefaultProps({
    data,
    rows: ['color'],
    cols: ['shape'],
    tableOptions: { dateFormatters: { shape: getTimeFormatter('%Y') } },
  });
  renderWithTheme(<TableRenderer {...props} />);

  // "2017" is the ISO year-only form and must render as that year, not as
  // 2.017 seconds past the epoch; a stringified epoch still coerces.
  expect(screen.getByText('2017')).toBeInTheDocument();
  expect(screen.getByText('2023')).toBeInTheDocument();
  expect(screen.queryByText('1970')).not.toBeInTheDocument();
});

test('TableRenderer passes four-digit year strings through to row header date formatters uncoerced', () => {
  const data = [
    { color: '2017', shape: 'circle', value: 1 },
    { color: '1700000000000', shape: 'circle', value: 2 },
  ];
  const props = buildDefaultProps({
    data,
    rows: ['color'],
    cols: ['shape'],
    tableOptions: { dateFormatters: { color: getTimeFormatter('%Y') } },
  });
  renderWithTheme(<TableRenderer {...props} />);

  expect(screen.getByText('2017')).toBeInTheDocument();
  expect(screen.getByText('2023')).toBeInTheDocument();
  expect(screen.queryByText('1970')).not.toBeInTheDocument();
});

test('TableRenderer passes short date keys through to header date formatters uncoerced', () => {
  const data = [
    { shape: '20260903', color: 'blue', value: 1 },
    { shape: '1700000000000', color: 'blue', value: 2 },
  ];
  const props = buildDefaultProps({
    data,
    rows: ['color'],
    cols: ['shape'],
    tableOptions: { dateFormatters: { shape: getTimeFormatter('%Y-%m-%d') } },
  });
  renderWithTheme(<TableRenderer {...props} />);

  // "20260903" is a YYYYMMDD date key, not an epoch offset. Coercing it to a
  // number would render it as 1970-01-01; a real stringified epoch still
  // coerces.
  expect(screen.getByText('20260903')).toBeInTheDocument();
  expect(screen.getByText('2023-11-14')).toBeInTheDocument();
  expect(screen.queryByText('1970-01-01')).not.toBeInTheDocument();
});

test('TableRenderer applies cellColorFormatters background and contrast color to column headers', () => {
  const cellColorFormatters = {
    shape: [
      {
        column: 'shape',
        getColorFromValue: (val: unknown) =>
          val === 'circle' ? '#ff0000' : undefined,
      },
    ],
  };
  const props = buildDefaultProps({
    tableOptions: { cellColorFormatters },
  });
  renderWithTheme(<TableRenderer {...props} />);

  // The matching column header should pick up the formatter's background
  // color and a contrast-aware text color from getTextColorForBackground.
  const formattedHeader = screen.getByText('circle').closest('th');
  expect(formattedHeader).not.toBeNull();
  expect(formattedHeader!.style.backgroundColor).not.toBe('');
  expect(formattedHeader!.style.color).not.toBe('');

  // The non-matching header should not get a background applied.
  const plainHeader = screen.getByText('square').closest('th');
  expect(plainHeader!.style.backgroundColor).toBe('');
});

test('TableRenderer applies cellColorFormatters background and contrast color to value cells', () => {
  // Value-cell formatters are matched against actual row/col key values
  // (not attribute names), so a formatter with column: 'blue' fires for
  // every value cell whose row key contains 'blue'.
  const cellColorFormatters = {
    color: [
      {
        column: 'blue',
        getColorFromValue: () => '#000000',
      },
    ],
  };
  const props = buildDefaultProps({
    tableOptions: { cellColorFormatters },
  });
  renderWithTheme(<TableRenderer {...props} />);

  const valueCells = Array.from(
    document.querySelectorAll<HTMLElement>('.pvtVal'),
  );
  expect(valueCells.length).toBeGreaterThan(0);

  // At least one value cell in the "blue" row should have both a background
  // and a contrast-aware text color applied.
  const formattedCells = valueCells.filter(
    cell => cell.style.backgroundColor !== '',
  );
  expect(formattedCells.length).toBeGreaterThan(0);
  formattedCells.forEach(cell => {
    expect(cell.style.color).not.toBe('');
  });
});

test('TableRenderer renders correct number of thead and tbody sections', () => {
  const props = buildDefaultProps();
  renderWithTheme(<TableRenderer {...props} />);

  const table = screen.getByRole('grid');

  // The table should have thead and tbody elements.
  const theadEl = table.querySelector('thead');
  const tbodyEl = table.querySelector('tbody');
  expect(theadEl).toBeInTheDocument();
  expect(tbodyEl).toBeInTheDocument();
});

/**
 * "Show values as" a fraction (percent_row/percent_col/percent_total): a pure
 * display transform over the already DB-correct rollup values in
 * TAGGED_COUNT_DATA (leaf cells = 1, row/col totals = 2, grand total = 4).
 * Reintroduces the pre-SIP-216 "Sum as Fraction of ..." display, but as a
 * standalone control rather than resurrecting the removed per-metric
 * "Aggregation function" selector -- see PivotData's constructor in
 * ../../src/react-pivottable/utilities.ts.
 */
function getCellTexts(className: string) {
  return screen
    .getAllByRole('gridcell')
    .filter(cell => cell.classList.contains(className))
    .map(cell => cell.textContent);
}

test('TableRenderer shows values as a percentage of the grand total', () => {
  const props = buildDefaultProps({
    data: TAGGED_COUNT_DATA,
    vals: ['value'],
    tableOptions: { rowTotals: true, colTotals: true },
    showValuesAs: 'percent_total',
  });
  renderWithTheme(<TableRenderer {...props} />);

  // Each leaf cell is 1 out of a grand total of 4.
  expect(getCellTexts('pvtVal')).toEqual(
    expect.arrayContaining(['25.0%', '25.0%', '25.0%', '25.0%']),
  );
  // Row and column totals are 2 out of 4.
  const rowTotalCells = getCellTexts('pvtTotal').filter(
    text => text === '50.0%',
  );
  expect(rowTotalCells.length).toBeGreaterThan(0);
  // The grand total is always 100% of itself.
  const grandTotalCells = screen
    .getAllByRole('gridcell')
    .filter(cell => cell.classList.contains('pvtGrandTotal'));
  expect(grandTotalCells).toHaveLength(1);
  expect(grandTotalCells[0]).toHaveTextContent('100.0%');
});

test('TableRenderer shows values as a percentage of the row total', () => {
  const props = buildDefaultProps({
    data: TAGGED_COUNT_DATA,
    vals: ['value'],
    tableOptions: { rowTotals: true, colTotals: true },
    showValuesAs: 'percent_row',
  });
  renderWithTheme(<TableRenderer {...props} />);

  // Each leaf cell (1) is half of its row's total (2).
  expect(getCellTexts('pvtVal')).toEqual(
    expect.arrayContaining(['50.0%', '50.0%', '50.0%', '50.0%']),
  );
  // A row total is 100% of itself.
  expect(getCellTexts('pvtTotal')).toEqual(expect.arrayContaining(['100.0%']));
});

test('TableRenderer shows values as a percentage of the column total', () => {
  const props = buildDefaultProps({
    data: TAGGED_COUNT_DATA,
    vals: ['value'],
    tableOptions: { rowTotals: true, colTotals: true },
    showValuesAs: 'percent_col',
  });
  renderWithTheme(<TableRenderer {...props} />);

  // Each leaf cell (1) is half of its column's total (2).
  expect(getCellTexts('pvtVal')).toEqual(
    expect.arrayContaining(['50.0%', '50.0%', '50.0%', '50.0%']),
  );
  // A column total is 100% of itself.
  expect(getCellTexts('pvtTotal')).toEqual(expect.arrayContaining(['100.0%']));
});

/**
 * Regression guard: when the metric pseudo-dimension collapses to the only
 * thing on an axis (the grand-total level), each metric's own grand total
 * must be used as the `showValuesAs` denominator -- not whichever metric's
 * record was pushed last into the shared "Metric-collapse totals" slot (see
 * `processRecord` in ../../src/react-pivottable/utilities.ts).
 */
const TAGGED_MULTI_METRIC_ON_COLUMNS = [
  // leaf cells for metric m1 (grand total 30)
  {
    color: 'blue',
    Metric: 'm1',
    value: 10,
    __rows: ['color'],
    __columns: ['Metric'],
    __metricKey: 'Metric',
  },
  {
    color: 'red',
    Metric: 'm1',
    value: 20,
    __rows: ['color'],
    __columns: ['Metric'],
    __metricKey: 'Metric',
  },
  // leaf cells for metric m2 (grand total 300) -- a different ratio so a
  // cross-metric mixup produces a distinctly wrong percentage.
  {
    color: 'blue',
    Metric: 'm2',
    value: 250,
    __rows: ['color'],
    __columns: ['Metric'],
    __metricKey: 'Metric',
  },
  {
    color: 'red',
    Metric: 'm2',
    value: 50,
    __rows: ['color'],
    __columns: ['Metric'],
    __metricKey: 'Metric',
  },
  // grand total level: rows = [], columns = [Metric]. m2 is pushed last.
  {
    Metric: 'm1',
    value: 30,
    __rows: [],
    __columns: ['Metric'],
    __metricKey: 'Metric',
  },
  {
    Metric: 'm2',
    value: 300,
    __rows: [],
    __columns: ['Metric'],
    __metricKey: 'Metric',
  },
];

test("TableRenderer divides percent_total by each metric's own grand total", () => {
  const props = buildDefaultProps({
    data: TAGGED_MULTI_METRIC_ON_COLUMNS,
    rows: ['color'],
    cols: ['Metric'],
    vals: ['value'],
    tableOptions: { rowTotals: true, colTotals: true },
    showValuesAs: 'percent_total',
  });
  renderWithTheme(<TableRenderer {...props} />);

  const cellTexts = getCellTexts('pvtVal');
  // m1: 10/30 and 20/30 -- correct only if m1's own grand total (30) is used.
  expect(cellTexts).toEqual(expect.arrayContaining(['33.3%', '66.7%']));
  // m2: 250/300 and 50/300.
  expect(cellTexts).toEqual(expect.arrayContaining(['83.3%', '16.7%']));
  // A "last metric wins" bug would divide m1's cells by m2's grand total
  // (300) instead, producing 3.3%/6.7%.
  expect(cellTexts).not.toEqual(expect.arrayContaining(['3.3%']));
  expect(cellTexts).not.toEqual(expect.arrayContaining(['6.7%']));
});

test('TableRenderer shows actual values when showValuesAs is unset (default)', () => {
  const props = buildDefaultProps({
    data: TAGGED_COUNT_DATA,
    vals: ['value'],
    tableOptions: { rowTotals: true, colTotals: true },
  });
  renderWithTheme(<TableRenderer {...props} />);

  // No percent signs anywhere -- the DB-computed values render as-is.
  const allCellTexts = screen
    .getAllByRole('gridcell')
    .map(cell => cell.textContent);
  expect(allCellTexts.some(text => text?.includes('%'))).toBe(false);
  expect(getCellTexts('pvtVal')).toEqual(
    expect.arrayContaining(['1.00', '1.00', '1.00', '1.00']),
  );
});

/**
 * Regression guard: the grand-total corner cell is a single shared aggregator
 * slot that "Metric-collapse totals" mirrors every metric's grand-total
 * record into (see `processRecord`), so it receives one record per metric
 * (m1 then m2 here). `cellValue`'s `push()` detects that the records disagree
 * on which metric they belong to and renders the cell blank -- there's no
 * meaningful single ratio for "m1 as a fraction of m1's total, or is it m2's,
 * mixed with m2's own numerator" -- rather than a fabricated number: neither
 * an obviously wrong cross-metric ratio (m2's 300 / m1's 30 = "1000.0%") nor
 * a self-consistent-looking but still meaningless 100% (m2 / m2, discarding
 * m1's contribution) is actually correct.
 */
test('TableRenderer blanks the grand-total corner cell instead of fabricating a cross-metric ratio in fraction mode', () => {
  const props = buildDefaultProps({
    data: TAGGED_MULTI_METRIC_ON_COLUMNS,
    rows: ['color'],
    cols: ['Metric'],
    vals: ['value'],
    tableOptions: { rowTotals: true, colTotals: true },
    showValuesAs: 'percent_total',
  });
  renderWithTheme(<TableRenderer {...props} />);

  const grandTotalCells = screen
    .getAllByRole('gridcell')
    .filter(cell => cell.classList.contains('pvtGrandTotal'));
  expect(grandTotalCells).toHaveLength(1);
  expect(grandTotalCells[0]).toHaveTextContent('');
});

/**
 * Regression guard: `processRecord`'s "Metric-collapse totals" mirrors the
 * same per-metric records into a row's own Total slot (not just the
 * grand-total corner) whenever the Metric axis collapses for that row -- here
 * "blue" receives both m1=10 and m2=250 into its own `.pvtTotal` cell through
 * the identical `cellValue`-based aggregator. A fix that only special-cased
 * the grand corner would leave this cell fabricating a value unnoticed.
 */
test('TableRenderer blanks a row total cell that combines two different metrics', () => {
  const props = buildDefaultProps({
    data: TAGGED_MULTI_METRIC_ON_COLUMNS,
    rows: ['color'],
    cols: ['Metric'],
    vals: ['value'],
    tableOptions: { rowTotals: true, colTotals: true },
  });
  renderWithTheme(<TableRenderer {...props} />);

  const blueRow = screen.getByText('blue').closest('tr');
  const rowTotalCell = blueRow?.querySelector('.pvtTotal');
  expect(rowTotalCell).toHaveTextContent('');
});

test('TableRenderer renders a mixed-metric Minimum total as blank, not "null"', () => {
  const props = buildDefaultProps({
    data: TAGGED_MULTI_METRIC_ON_COLUMNS,
    rows: ['color'],
    cols: ['Metric'],
    vals: ['value'],
    aggregateFunction: 'Minimum',
    tableOptions: { rowTotals: true, colTotals: true },
  });
  renderWithTheme(<TableRenderer {...props} />);

  const grandTotalCells = screen
    .getAllByRole('gridcell')
    .filter(cell => cell.classList.contains('pvtGrandTotal'));
  expect(grandTotalCells).toHaveLength(1);
  expect(grandTotalCells[0].textContent).toBe('');
  expect(
    screen.getAllByRole('gridcell').some(c => c.textContent === 'null'),
  ).toBe(false);
});

/**
 * Regression guard: a DB-computed value can be a genuine SQL NULL (e.g. AVG
 * over an empty group). `null / acc` coerces to `0` in JS, which would
 * previously render a measured "0.0%" for a cell that renders blank in
 * "Actual values" mode. Fraction mode must preserve that blank instead of
 * turning an undefined value into a measured zero.
 */
const TAGGED_DATA_WITH_NULL_LEAF = [
  {
    color: 'blue',
    shape: 'circle',
    value: null,
    __rows: ['color'],
    __columns: ['shape'],
  },
  {
    color: 'blue',
    shape: 'square',
    value: 20,
    __rows: ['color'],
    __columns: ['shape'],
  },
  {
    color: 'red',
    shape: 'circle',
    value: 30,
    __rows: ['color'],
    __columns: ['shape'],
  },
  {
    color: 'red',
    shape: 'square',
    value: 40,
    __rows: ['color'],
    __columns: ['shape'],
  },
  { color: 'blue', value: 20, __rows: ['color'], __columns: [] },
  { color: 'red', value: 70, __rows: ['color'], __columns: [] },
  { shape: 'circle', value: 30, __rows: [], __columns: ['shape'] },
  { shape: 'square', value: 60, __rows: [], __columns: ['shape'] },
  { value: 90, __rows: [], __columns: [] },
];

test('TableRenderer keeps a null metric value blank in fraction mode instead of showing 0.0%', () => {
  const props = buildDefaultProps({
    data: TAGGED_DATA_WITH_NULL_LEAF,
    rows: ['color'],
    cols: ['shape'],
    vals: ['value'],
    tableOptions: { rowTotals: true, colTotals: true },
    showValuesAs: 'percent_row',
  });
  renderWithTheme(<TableRenderer {...props} />);

  const cellTexts = getCellTexts('pvtVal');
  expect(cellTexts).not.toContain('0.0%');
  expect(cellTexts).toContain('');
  // The non-null sibling cell in the same row still divides correctly
  // (20 / 20 row total).
  expect(cellTexts).toContain('100.0%');
});

/**
 * Regression guard: the denominator (not just the numerator) can itself be a
 * genuine SQL NULL -- e.g. a row total that's an AVG over an empty group.
 * `numerator / null` coerces to `numerator / 0` in JS, producing `Infinity`
 * (for a nonzero numerator) instead of the blank cell that a missing/null
 * total should render as everywhere else.
 */
const TAGGED_DATA_WITH_NULL_ROW_TOTAL = [
  {
    color: 'blue',
    shape: 'circle',
    value: 10,
    __rows: ['color'],
    __columns: ['shape'],
  },
  {
    color: 'blue',
    shape: 'square',
    value: 20,
    __rows: ['color'],
    __columns: ['shape'],
  },
  // blue's row total is itself null (e.g. AVG over an empty group).
  { color: 'blue', value: null, __rows: ['color'], __columns: [] },
];

test('TableRenderer keeps cells blank in fraction mode when the denominator total is null', () => {
  const props = buildDefaultProps({
    data: TAGGED_DATA_WITH_NULL_ROW_TOTAL,
    rows: ['color'],
    cols: ['shape'],
    vals: ['value'],
    tableOptions: { rowTotals: true, colTotals: true },
    showValuesAs: 'percent_row',
  });
  renderWithTheme(<TableRenderer {...props} />);

  const cellTexts = getCellTexts('pvtVal');
  expect(cellTexts).not.toEqual(
    expect.arrayContaining([expect.stringContaining('Infinity')]),
  );
  expect(cellTexts).not.toEqual(
    expect.arrayContaining([expect.stringContaining('NaN')]),
  );
  expect(cellTexts).toEqual(['', '']);
});

/**
 * The rendered text alone can't distinguish `null` from `Infinity`/`NaN` --
 * the shared number formatter already blanks any non-finite value, so the
 * DOM-level test above would pass even without the `acc === null` guard.
 * Assert the aggregator's own value() contract directly: it must return
 * `null` (not a non-finite number) when the denominator total is null, since
 * other code paths that read `.value()` outside of `.format()` -- e.g.
 * value-based row/column sorting -- rely on that contract to treat it as "no
 * value" the same way an actually-missing total does.
 */
test("fractionOf's value() returns null, not Infinity, when the denominator total is null", () => {
  const pivotData = new PivotData({
    data: TAGGED_DATA_WITH_NULL_ROW_TOTAL,
    rows: ['color'],
    cols: ['shape'],
    vals: ['value'],
    showValuesAs: 'percent_row',
  });

  expect(pivotData.getAggregator(['blue'], ['circle']).value()).toBeNull();
  expect(pivotData.getAggregator(['blue'], ['square']).value()).toBeNull();
});

/**
 * Regression guard: `buildGroupbyCombinations` requests the denominator's
 * rollup level whenever a percent `showValuesAs` is active, but if a cached
 * response predates that (e.g. a stale query result), the level a percent
 * mode needs can be absent from the data entirely. The denominator aggregator
 * then never receives a push and its underlying value stays `null`, which
 * would produce `Infinity` (JS coerces `null` to `0` under `/`) rather than
 * throwing -- the shared number formatter must render that as blank instead
 * of leaking `Infinity%`/`NaN%` into the cell.
 */
test('TableRenderer renders blank instead of NaN%/Infinity% when the denominator level is missing', () => {
  // Leaf cells and the grand total are present, but the row-total level
  // (`__rows: ['color'], __columns: []`) that `percent_row` needs is not --
  // simulating a response fetched before the denominator level was requested.
  const dataMissingRowTotals = TAGGED_COUNT_DATA.filter(
    record => !(record.__rows.length === 1 && record.__columns.length === 0),
  );
  const props = buildDefaultProps({
    data: dataMissingRowTotals,
    vals: ['value'],
    tableOptions: { rowTotals: false, colTotals: true },
    showValuesAs: 'percent_row',
  });
  renderWithTheme(<TableRenderer {...props} />);

  const cellTexts = getCellTexts('pvtVal');
  expect(cellTexts.length).toBeGreaterThan(0);
  cellTexts.forEach(text => {
    expect(text).not.toMatch(/NaN|Infinity/);
  });
  expect(cellTexts).toEqual(expect.arrayContaining(['']));
});

/**
 * Regression guard: a per-metric custom formatter (currency, decimal
 * precision, etc.) doesn't apply to a ratio, so `PivotData` disables
 * `formattedAggregators` entirely whenever a fraction `showValuesAs` is
 * active (see the constructor in ../../src/react-pivottable/utilities.ts).
 * A cell whose group would otherwise pick up a custom formatter must still
 * render as a plain percentage.
 */
test('TableRenderer ignores customFormatters while showValuesAs is a percentage', () => {
  const customFormatters = {
    color: {
      blue: () => 'CUSTOM',
    },
  };
  const props = buildDefaultProps({
    data: TAGGED_COUNT_DATA,
    vals: ['value'],
    tableOptions: { rowTotals: true, colTotals: true },
    showValuesAs: 'percent_row',
    customFormatters,
  });
  renderWithTheme(<TableRenderer {...props} />);

  const cellTexts = getCellTexts('pvtVal');
  expect(cellTexts).not.toEqual(expect.arrayContaining(['CUSTOM']));
  // Each leaf cell (1) is still half of its row's total (2).
  expect(cellTexts).toEqual(
    expect.arrayContaining(['50.0%', '50.0%', '50.0%', '50.0%']),
  );
});

const NESTED_ROW_DATA = [
  {
    country: 'US',
    city: 'NYC',
    shape: 'circle',
    value: 10,
    __rows: ['country', 'city'],
    __columns: ['shape'],
  },
  {
    country: 'US',
    city: 'LA',
    shape: 'circle',
    value: 20,
    __rows: ['country', 'city'],
    __columns: ['shape'],
  },
  {
    country: 'UK',
    city: 'London',
    shape: 'circle',
    value: 30,
    __rows: ['country', 'city'],
    __columns: ['shape'],
  },
  {
    country: 'US',
    shape: 'circle',
    value: 30,
    __rows: ['country'],
    __columns: ['shape'],
  },
  {
    country: 'UK',
    shape: 'circle',
    value: 30,
    __rows: ['country'],
    __columns: ['shape'],
  },
];

const THREE_LEVEL_ROW_DATA = [
  {
    country: 'US',
    region: 'West',
    city: 'LA',
    value: 1,
    __rows: ['country', 'region', 'city'],
    __columns: [],
  },
  {
    country: 'US',
    region: 'West',
    city: 'SF',
    value: 2,
    __rows: ['country', 'region', 'city'],
    __columns: [],
  },
  {
    country: 'US',
    region: 'East',
    city: 'NYC',
    value: 4,
    __rows: ['country', 'region', 'city'],
    __columns: [],
  },
  {
    country: 'US',
    region: 'West',
    value: 3,
    __rows: ['country', 'region'],
    __columns: [],
  },
  {
    country: 'US',
    region: 'East',
    value: 4,
    __rows: ['country', 'region'],
    __columns: [],
  },
  { country: 'US', value: 7, __rows: ['country'], __columns: [] },
];

function clickRowGroupToggle(label: string) {
  const labelNode = screen.getByText(label);
  const toggle = labelNode.closest('th')?.querySelector('button.toggle');
  if (!toggle) {
    throw new Error(`No row-group toggle for ${label}`);
  }
  fireEvent.click(toggle);
}

test('TableRenderer keeps nested rows expanded when collapseRows is off', () => {
  const props = buildDefaultProps({
    data: NESTED_ROW_DATA,
    rows: ['country', 'city'],
    cols: ['shape'],
    vals: ['value'],
    tableOptions: { rowSubTotals: true, collapseRows: false },
  });
  renderWithTheme(<TableRenderer {...props} />);

  expect(screen.getByText('NYC')).toBeInTheDocument();
  expect(screen.getByText('LA')).toBeInTheDocument();
  expect(screen.getByText('London')).toBeInTheDocument();
});

test('TableRenderer collapses row groups by default and still expands one group', () => {
  const props = buildDefaultProps({
    data: NESTED_ROW_DATA,
    rows: ['country', 'city'],
    cols: ['shape'],
    vals: ['value'],
    tableOptions: { rowSubTotals: true, collapseRows: true },
  });
  renderWithTheme(<TableRenderer {...props} />);

  expect(screen.getByText('US')).toBeInTheDocument();
  expect(screen.getByText('UK')).toBeInTheDocument();
  expect(screen.queryByText('NYC')).not.toBeInTheDocument();
  expect(screen.queryByText('LA')).not.toBeInTheDocument();
  expect(screen.queryByText('London')).not.toBeInTheDocument();
  expect(screen.getAllByText('Subtotal').length).toBeGreaterThan(0);

  clickRowGroupToggle('US');

  expect(screen.getByText('NYC')).toBeInTheDocument();
  expect(screen.getByText('LA')).toBeInTheDocument();
  expect(screen.queryByText('London')).not.toBeInTheDocument();

  clickRowGroupToggle('US');

  expect(screen.queryByText('NYC')).not.toBeInTheDocument();
  expect(screen.queryByText('LA')).not.toBeInTheDocument();
});

test('TableRenderer keeps the next row level collapsed after expanding a parent', () => {
  const props = buildDefaultProps({
    data: THREE_LEVEL_ROW_DATA,
    rows: ['country', 'region', 'city'],
    cols: [],
    vals: ['value'],
    tableOptions: { rowSubTotals: true, collapseRows: true },
  });
  renderWithTheme(<TableRenderer {...props} />);

  expect(screen.queryByText('West')).not.toBeInTheDocument();
  expect(screen.queryByText('LA')).not.toBeInTheDocument();

  clickRowGroupToggle('US');

  expect(screen.getByText('West')).toBeInTheDocument();
  expect(screen.getByText('East')).toBeInTheDocument();
  expect(screen.queryByText('LA')).not.toBeInTheDocument();
  expect(screen.queryByText('NYC')).not.toBeInTheDocument();

  clickRowGroupToggle('West');

  expect(screen.getByText('LA')).toBeInTheDocument();
  expect(screen.getByText('SF')).toBeInTheDocument();
  expect(screen.queryByText('NYC')).not.toBeInTheDocument();
});

test('TableRenderer resets manual expansions when collapseRows flips', () => {
  const collapsed = buildDefaultProps({
    data: NESTED_ROW_DATA,
    rows: ['country', 'city'],
    cols: ['shape'],
    vals: ['value'],
    tableOptions: { rowSubTotals: true, collapseRows: true },
  });
  const expanded = buildDefaultProps({
    data: NESTED_ROW_DATA,
    rows: ['country', 'city'],
    cols: ['shape'],
    vals: ['value'],
    tableOptions: { rowSubTotals: true, collapseRows: false },
  });
  const { rerender } = renderWithTheme(<TableRenderer {...collapsed} />);

  clickRowGroupToggle('US');
  expect(screen.getByText('NYC')).toBeInTheDocument();

  rerender(
    <ThemeProvider theme={supersetTheme}>
      <TableRenderer {...expanded} />
    </ThemeProvider>,
  );
  expect(screen.getByText('NYC')).toBeInTheDocument();

  rerender(
    <ThemeProvider theme={supersetTheme}>
      <TableRenderer {...collapsed} />
    </ThemeProvider>,
  );
  expect(screen.queryByText('NYC')).not.toBeInTheDocument();
});

test('TableRenderer ignores collapseRows when row subtotals are off', () => {
  const props = buildDefaultProps({
    data: NESTED_ROW_DATA,
    rows: ['country', 'city'],
    cols: ['shape'],
    vals: ['value'],
    tableOptions: { rowSubTotals: false, collapseRows: true },
  });
  renderWithTheme(<TableRenderer {...props} />);

  expect(screen.getByText('NYC')).toBeInTheDocument();
  expect(screen.getByText('London')).toBeInTheDocument();
});

const NESTED_COL_DATA = [
  {
    kind: 'fruit',
    item: 'apple',
    metric: 'sales',
    value: 1,
    __rows: ['metric'],
    __columns: ['kind', 'item'],
  },
  {
    kind: 'fruit',
    item: 'pear',
    metric: 'sales',
    value: 2,
    __rows: ['metric'],
    __columns: ['kind', 'item'],
  },
  {
    kind: 'veg',
    item: 'leek',
    metric: 'sales',
    value: 4,
    __rows: ['metric'],
    __columns: ['kind', 'item'],
  },
  {
    kind: 'fruit',
    metric: 'sales',
    value: 3,
    __rows: ['metric'],
    __columns: ['kind'],
  },
  {
    kind: 'veg',
    metric: 'sales',
    value: 4,
    __rows: ['metric'],
    __columns: ['kind'],
  },
];

function buildDepthProps(tableOptions: Record<string, unknown>, depth = 0) {
  return buildDefaultProps({
    data: THREE_LEVEL_ROW_DATA,
    rows: ['country', 'region', 'city'],
    cols: [],
    vals: ['value'],
    tableOptions,
    defaultRowExpansionDepth: depth,
  });
}

function rerenderWithTheme(
  rerender: (ui: ReactElement) => void,
  props: Record<string, unknown>,
) {
  rerender(
    <ThemeProvider theme={supersetTheme}>
      <TableRenderer {...(props as ReturnType<typeof buildDefaultProps>)} />
    </ThemeProvider>,
  );
}

test('TableRenderer collapses rows below the default row expansion depth', () => {
  const props = buildDepthProps({ rowSubTotals: true }, 2);
  renderWithTheme(<TableRenderer {...props} />);

  expect(screen.getByText('US')).toBeInTheDocument();
  expect(screen.getByText('West')).toBeInTheDocument();
  expect(screen.getByText('East')).toBeInTheDocument();
  expect(screen.queryByText('LA')).not.toBeInTheDocument();
  expect(screen.queryByText('NYC')).not.toBeInTheDocument();

  clickRowGroupToggle('West');

  expect(screen.getByText('LA')).toBeInTheDocument();
  expect(screen.getByText('SF')).toBeInTheDocument();
  expect(screen.queryByText('NYC')).not.toBeInTheDocument();
});

test.each([MetricsLayoutEnum.ROWS, MetricsLayoutEnum.COLUMNS])(
  'TableRenderer keeps the first dimension visible with a leading metric on %s',
  leadingMetricAxis => {
    const names = ['Metric', 'kind', 'item'];
    const metricsOnRows = leadingMetricAxis === MetricsLayoutEnum.ROWS;
    const data = [
      { Metric: 'sales', kind: 'fruit', item: 'apple', value: 3 },
      { Metric: 'sales', kind: 'fruit', value: 3 },
      { Metric: 'sales', value: 3 },
    ].map((record, index) => {
      const level = names.slice(0, names.length - index);
      return {
        ...record,
        __metricKey: 'Metric',
        __rows: metricsOnRows ? level : [],
        __columns: metricsOnRows ? [] : level,
      };
    });
    const props = buildDefaultProps({
      data,
      rows: metricsOnRows ? names : [],
      cols: metricsOnRows ? [] : names,
      vals: ['value'],
      tableOptions: { rowSubTotals: true, colSubTotals: true },
      leadingMetricAxis,
      defaultRowExpansionDepth: 1,
      defaultColExpansionDepth: 1,
    });
    renderWithTheme(<TableRenderer {...props} />);

    expect(screen.getByText('fruit')).toBeInTheDocument();
    expect(screen.queryByText('apple')).not.toBeInTheDocument();
  },
);

test('TableRenderer re-applies the default row expansion depth when it changes', () => {
  const { rerender } = renderWithTheme(
    <TableRenderer {...buildDepthProps({ rowSubTotals: true }, 0)} />,
  );
  expect(screen.getByText('LA')).toBeInTheDocument();

  rerenderWithTheme(rerender, buildDepthProps({ rowSubTotals: true }, 1));
  expect(screen.getByText('US')).toBeInTheDocument();
  expect(screen.queryByText('West')).not.toBeInTheDocument();
  expect(screen.queryByText('LA')).not.toBeInTheDocument();

  rerenderWithTheme(rerender, buildDepthProps({ rowSubTotals: true }, 2));
  expect(screen.getByText('West')).toBeInTheDocument();
  expect(screen.queryByText('LA')).not.toBeInTheDocument();

  rerenderWithTheme(rerender, buildDepthProps({ rowSubTotals: true }, 0));
  expect(screen.getByText('LA')).toBeInTheDocument();
});

test('TableRenderer resets manual toggles when the default row expansion depth changes', () => {
  const { rerender } = renderWithTheme(
    <TableRenderer {...buildDepthProps({ rowSubTotals: true }, 2)} />,
  );
  clickRowGroupToggle('West');
  expect(screen.getByText('LA')).toBeInTheDocument();

  // Depth 1 collapses West by default. A surviving manual expand of West
  // would keep LA visible once US is expanded.
  rerenderWithTheme(rerender, buildDepthProps({ rowSubTotals: true }, 1));
  clickRowGroupToggle('US');
  expect(screen.getByText('West')).toBeInTheDocument();
  expect(screen.queryByText('LA')).not.toBeInTheDocument();
});

test('TableRenderer lets collapseRows override the default row expansion depth', () => {
  const props = buildDepthProps({ rowSubTotals: true, collapseRows: true }, 2);
  renderWithTheme(<TableRenderer {...props} />);

  expect(screen.getByText('US')).toBeInTheDocument();
  expect(screen.queryByText('West')).not.toBeInTheDocument();
  expect(screen.queryByText('LA')).not.toBeInTheDocument();
});

test('TableRenderer ignores the default row expansion depth when row subtotals are off', () => {
  const props = buildDepthProps({ rowSubTotals: false }, 1);
  renderWithTheme(<TableRenderer {...props} />);

  expect(screen.getByText('West')).toBeInTheDocument();
  expect(screen.getByText('LA')).toBeInTheDocument();
  expect(screen.getByText('NYC')).toBeInTheDocument();
});

test('TableRenderer collapses column groups below the default column expansion depth', () => {
  const buildColProps = (depth: number) =>
    buildDefaultProps({
      data: NESTED_COL_DATA,
      rows: ['metric'],
      cols: ['kind', 'item'],
      vals: ['value'],
      tableOptions: { colSubTotals: true },
      defaultColExpansionDepth: depth,
    });
  const { rerender } = renderWithTheme(<TableRenderer {...buildColProps(1)} />);

  expect(screen.getByText('fruit')).toBeInTheDocument();
  expect(screen.getByText('veg')).toBeInTheDocument();
  expect(screen.queryByText('apple')).not.toBeInTheDocument();
  expect(screen.queryByText('leek')).not.toBeInTheDocument();

  const toggle = screen
    .getByText('fruit')
    .closest('th')
    ?.querySelector('button.toggle');
  if (!toggle) {
    throw new Error('No column-group toggle for fruit');
  }
  fireEvent.click(toggle);
  expect(screen.getByText('apple')).toBeInTheDocument();
  expect(screen.queryByText('leek')).not.toBeInTheDocument();

  rerenderWithTheme(rerender, buildColProps(0));
  expect(screen.getByText('apple')).toBeInTheDocument();
  expect(screen.getByText('leek')).toBeInTheDocument();
});

test('TableRenderer does not treat prototype key names as collapsed', () => {
  // Leaf keys are `constructor\\0NYC`, so PivotData can store them. The
  // ancestor walk still looks up the bare prefix `constructor` / `toString`.
  const data = [
    {
      group: 'constructor',
      city: 'NYC',
      value: 1,
      __rows: ['group', 'city'],
      __columns: [],
    },
    {
      group: 'toString',
      city: 'LA',
      value: 2,
      __rows: ['group', 'city'],
      __columns: [],
    },
  ];
  const props = buildDefaultProps({
    data,
    rows: ['group', 'city'],
    cols: [],
    vals: ['value'],
    tableOptions: { rowSubTotals: true, collapseRows: false },
  });
  renderWithTheme(<TableRenderer {...props} />);

  expect(screen.getByText('NYC')).toBeInTheDocument();
  expect(screen.getByText('LA')).toBeInTheDocument();
});

test('TableRenderer keeps metrics-on-rows leaves visible when the metric prefix has no subtotal', () => {
  // Combine metrics off prepends the metric. The metric-only rollup is not
  // queried, so ['count'] is not a subtotal and must not hide ['count', 'US'].
  const data = [
    {
      Metric: 'count',
      country: 'US',
      value: 10,
      __rows: ['Metric', 'country'],
      __columns: [],
    },
    {
      Metric: 'count',
      country: 'UK',
      value: 4,
      __rows: ['Metric', 'country'],
      __columns: [],
    },
  ];
  const props = buildDefaultProps({
    data,
    rows: ['Metric', 'country'],
    cols: [],
    vals: ['value'],
    tableOptions: { rowSubTotals: true, colTotals: false, collapseRows: true },
  });
  renderWithTheme(<TableRenderer {...props} />);

  expect(screen.getByText('US')).toBeInTheDocument();
  expect(screen.getByText('UK')).toBeInTheDocument();
});

test('TableRenderer keeps combined metric rows visible when intermediate rollups are omitted', () => {
  // Combine metrics on appends the metric and drops intermediate row rollups,
  // so ['US', 'NYC', 'count'] has no subtotal ancestors to collapse under.
  const data = [
    {
      country: 'US',
      city: 'NYC',
      Metric: 'count',
      value: 10,
      __rows: ['country', 'city', 'Metric'],
      __columns: [],
    },
    {
      country: 'US',
      city: 'LA',
      Metric: 'count',
      value: 20,
      __rows: ['country', 'city', 'Metric'],
      __columns: [],
    },
  ];
  const props = buildDefaultProps({
    data,
    rows: ['country', 'city', 'Metric'],
    cols: [],
    vals: ['value'],
    tableOptions: { rowSubTotals: true, colTotals: false, collapseRows: true },
  });
  renderWithTheme(<TableRenderer {...props} />);

  expect(screen.getByText('US')).toBeInTheDocument();
  expect(screen.getByText('NYC')).toBeInTheDocument();
  expect(screen.getByText('LA')).toBeInTheDocument();
});

test('TableRenderer still default-collapses a real subtotal under a metric row', () => {
  const data = [
    {
      Metric: 'count',
      country: 'US',
      city: 'NYC',
      value: 10,
      __rows: ['Metric', 'country', 'city'],
      __columns: [],
    },
    {
      Metric: 'count',
      country: 'US',
      value: 10,
      __rows: ['Metric', 'country'],
      __columns: [],
    },
  ];
  const props = buildDefaultProps({
    data,
    rows: ['Metric', 'country', 'city'],
    cols: [],
    vals: ['value'],
    tableOptions: { rowSubTotals: true, colTotals: false, collapseRows: true },
  });
  renderWithTheme(<TableRenderer {...props} />);

  expect(screen.getByText('US')).toBeInTheDocument();
  expect(screen.queryByText('NYC')).not.toBeInTheDocument();

  clickRowGroupToggle('US');

  expect(screen.getByText('NYC')).toBeInTheDocument();
});

/**
 * #44724: an aggregation cell must be formatted with the formatter of the metric
 * it aggregates, not with the chart-level `defaultFormatter`. `sales` is a
 * currency metric, so every one of its cells -- body, column total and the
 * grand-total corner -- has to read like money. Before the fix the grand-total
 * corner was built straight from `defaultFormatter` and rendered as a bare
 * "300.00".
 */
const CURRENCY_TAGGED_DATA = [
  // leaf cells: rows = [color], columns = [Metric]
  {
    color: 'blue',
    Metric: 'sales',
    value: 100,
    __rows: ['color'],
    __columns: ['Metric'],
    __metricKey: 'Metric',
  },
  {
    color: 'red',
    Metric: 'sales',
    value: 200,
    __rows: ['color'],
    __columns: ['Metric'],
    __metricKey: 'Metric',
  },
  // column total: rows = [], columns = [Metric]
  {
    Metric: 'sales',
    value: 300,
    __rows: [],
    __columns: ['Metric'],
    __metricKey: 'Metric',
  },
  // grand total: rows = [], columns = []
  { Metric: 'sales', value: 300, __rows: [], __columns: [] },
];

const defaultNumberFormatter = (x: number) => x.toFixed(2);
const currencyFormatter = (x: number) => `$${x.toFixed(2)}`;

test('TableRenderer formats the grand total with the metric formatter', () => {
  const props = buildDefaultProps({
    data: CURRENCY_TAGGED_DATA,
    rows: ['color'],
    cols: ['Metric'],
    vals: ['value'],
    tableOptions: { rowTotals: true, colTotals: true },
    defaultFormatter: defaultNumberFormatter,
    customFormatters: { Metric: { sales: currencyFormatter } },
  });
  renderWithTheme(<TableRenderer {...props} />);

  // Body cells and the column total already used the metric formatter; assert
  // them so a regression anywhere in the chain is caught here too.
  expect(getCellTexts('pvtVal')).toEqual(['$100.00', '$200.00']);
  // `pvtTotal` covers both the right-hand row totals and the bottom column
  // total. Only the column total is scoped to `sales` here: a row total spans
  // the whole metric axis, so with several metrics on it there is no single
  // correct formatter to apply -- deciding that is #44725, and `getFormattedAggregator`
  // deliberately falls back to the default for that case.
  expect(getCellTexts('pvtTotal')).toEqual(expect.arrayContaining(['$300.00']));

  // The grand-total corner aggregates that same single metric, so it must use
  // the same formatter rather than falling back to the default.
  const grandTotalCells = screen
    .getAllByRole('gridcell')
    .filter(cell => cell.classList.contains('pvtGrandTotal'));
  expect(grandTotalCells.length).toBe(1);
  expect(grandTotalCells[0]).toHaveTextContent('$300.00');
  expect(grandTotalCells[0].textContent).not.toMatch(/^300\.00$/);
});

test('TableRenderer keeps each metric aggregation on its own formatter', () => {
  const rateFormatter = (x: number) => `${x.toFixed(3)} r`;
  const props = buildDefaultProps({
    data: CURRENCY_TAGGED_DATA.map(record =>
      record.Metric === 'sales'
        ? { ...record, Metric: 'rate', value: record.value / 100 }
        : record,
    ),
    rows: ['color'],
    cols: ['Metric'],
    vals: ['value'],
    tableOptions: { rowTotals: true, colTotals: true },
    defaultFormatter: defaultNumberFormatter,
    customFormatters: { Metric: { rate: rateFormatter } },
  });
  renderWithTheme(<TableRenderer {...props} />);

  expect(getCellTexts('pvtVal')).toEqual(['1.000 r', '2.000 r']);
  expect(getCellTexts('pvtTotal')).toEqual(expect.arrayContaining(['3.000 r']));

  const grandTotalCells = screen
    .getAllByRole('gridcell')
    .filter(cell => cell.classList.contains('pvtGrandTotal'));
  expect(grandTotalCells.length).toBe(1);
  expect(grandTotalCells[0]).toHaveTextContent('3.000 r');
});

test.each([
  { hideEmptyColumns: false, sortColumn: 'B' },
  { hideEmptyColumns: false, sortColumn: 'C' },
  { hideEmptyColumns: true, sortColumn: 'C' },
])(
  'reset sorting when empty-column visibility changes ($hideEmptyColumns, $sortColumn)',
  ({ hideEmptyColumns, sortColumn }) => {
    const props = buildDefaultProps({
      rows: ['row'],
      cols: ['column'],
      vals: ['value'],
      aggregateFunction: 'Sum',
      data: ['first', 'second'].flatMap(row => [
        { row, column: 'A', value: 1 },
        { row, column: 'B', value: null },
        { row, column: 'C', value: row === 'first' ? 20 : 10 },
      ]),
    });
    const { container, rerender } = renderWithTheme(
      <TableRenderer {...props} hideEmptyColumns={hideEmptyColumns} />,
    );
    const sort = (column: string) => {
      const header = Array.from(
        container.querySelectorAll('th.pvtColLabel'),
      ).find(node => node.textContent === column)!;
      fireEvent.click(header.querySelector('.anticon')!);
    };
    const rowLabels = () =>
      Array.from(container.querySelectorAll('th.pvtRowLabel')).map(
        node => node.textContent,
      );
    sort(sortColumn);
    expect(
      screen.getByRole('button', { name: `Sorted by ${sortColumn} ascending` }),
    ).toBeInTheDocument();
    if (sortColumn === 'C') expect(rowLabels()).toEqual(['second', 'first']);
    rerender(
      <ThemeProvider theme={supersetTheme}>
        <TableRenderer {...props} hideEmptyColumns={!hideEmptyColumns} />
      </ThemeProvider>,
    );
    expect(
      screen.queryByRole('button', { name: /Sorted by/ }),
    ).not.toBeInTheDocument();
    expect(rowLabels()).toEqual(['first', 'second']);
    sort('C');
    expect(
      screen.getByRole('button', { name: 'Sorted by C ascending' }),
    ).toBeInTheDocument();
    expect(rowLabels()).toEqual(['second', 'first']);
  },
);

test('does not truncate row header labels when rowLabelMaxWidth is omitted', () => {
  const props = buildDefaultProps({
    rows: ['color'],
    cols: ['shape'],
    vals: ['value'],
    aggregateFunction: 'Sum',
    data: [
      {
        color: 'very_long_row_label_without_truncation',
        shape: 'circle',
        value: 10,
      },
    ],
  });
  const { container } = renderWithTheme(<TableRenderer {...props} />);
  const rowHeader = container.querySelector('th.pvtRowLabel');
  expect(rowHeader).toBeInTheDocument();
  expect(rowHeader?.querySelector('.pvtRowLabelText')).toBeNull();
});

const longGroup = 'extremely_long_category_name_that_should_truncate';
const longLeaf = 'extremely_long_subcategory_name_that_should_truncate';

const renderTruncated = (
  data: Record<string, unknown>[],
  extraProps: Record<string, unknown> = {},
) => {
  const props = buildDefaultProps({
    rows: ['category', 'subcategory'],
    cols: ['shape'],
    vals: ['value'],
    aggregateFunction: 'Sum',
    tableOptions: { rowSubTotals: true },
    data,
  });
  return renderWithTheme(
    <TableRenderer {...props} rowLabelMaxWidth={120} {...extraProps} />,
  );
};

const mockOverflow = (overflowing: boolean) => {
  jest.spyOn(HTMLElement.prototype, 'offsetWidth', 'get').mockReturnValue(120);
  jest
    .spyOn(HTMLElement.prototype, 'scrollWidth', 'get')
    .mockReturnValue(overflowing ? 300 : 80);
};

afterEach(() => {
  jest.restoreAllMocks();
});

test('truncates plain and subtotal-toggle row labels with rowLabelMaxWidth', () => {
  mockOverflow(true);
  const { container } = renderTruncated([
    {
      category: longGroup,
      subcategory: longLeaf,
      shape: 'circle',
      value: 10,
    },
  ]);

  const toggleVal = container.querySelector('th.pvtRowLabel .toggle-val');
  expect(toggleVal).toBeInTheDocument();
  expect(toggleVal).toHaveAttribute('title', longGroup);
  expect(toggleVal).toHaveStyle({
    maxWidth: '120px',
    overflow: 'hidden',
    textOverflow: 'ellipsis',
    whiteSpace: 'nowrap',
  });
  expect(
    container.querySelector('th.pvtRowLabel button.toggle'),
  ).toBeInTheDocument();

  const leafLabel = container.querySelector('th.pvtRowLabel .pvtRowLabelText');
  expect(leafLabel).toBeInTheDocument();
  expect(leafLabel).toHaveAttribute('title', longLeaf);
  expect(leafLabel).toHaveStyle({
    maxWidth: '120px',
    overflow: 'hidden',
    textOverflow: 'ellipsis',
    whiteSpace: 'nowrap',
  });
});

test('does not set a title on labels that fit', () => {
  mockOverflow(false);
  const { container } = renderTruncated([
    { category: 'short', subcategory: 'tiny', shape: 'circle', value: 10 },
  ]);

  expect(
    container.querySelector('th.pvtRowLabel .toggle-val'),
  ).not.toHaveAttribute('title');
  expect(
    container.querySelector('th.pvtRowLabel .pvtRowLabelText'),
  ).not.toHaveAttribute('title');
});

test('uses plain text for the title when HTML rendering is on', () => {
  mockOverflow(true);
  const { container } = renderTruncated(
    [
      {
        category: `<b>${longGroup}</b>`,
        subcategory: `<i>${longLeaf}</i>`,
        shape: 'circle',
        value: 10,
      },
    ],
    { allowRenderHtml: true },
  );

  expect(container.querySelector('th.pvtRowLabel .toggle-val')).toHaveAttribute(
    'title',
    longGroup,
  );
  expect(
    container.querySelector('th.pvtRowLabel .pvtRowLabelText'),
  ).toHaveAttribute('title', longLeaf);
});

const iconFormatter = (
  column: string,
  icon: FormattingIcon,
  iconAlign: 'prefix' | 'suffix' = 'prefix',
  matches: (value: unknown) => boolean = () => true,
): IconFormatters[number] => ({
  column,
  iconAlign,
  getIconFromValue: value => (matches(value) ? icon : undefined),
});

test('getCellIcons returns no icons without formatters', () => {
  expect(getCellIcons(['blue'], 1, undefined)).toEqual({
    prefix: [],
    suffix: [],
  });
});

test('getCellIcons groups icons by position for the matching keys', () => {
  const formatters = {
    metric: [
      iconFormatter('blue', FormattingIcon.Check, 'prefix'),
      iconFormatter('blue', FormattingIcon.Close, 'suffix'),
      iconFormatter('other', FormattingIcon.Warning, 'prefix'),
    ],
  };

  expect(getCellIcons(['blue', 'circle'], 5, formatters)).toEqual({
    prefix: [FormattingIcon.Check],
    suffix: [FormattingIcon.Close],
  });
});

test('getCellIcons skips icons whose condition is not met', () => {
  const formatters = {
    metric: [
      iconFormatter(
        'blue',
        FormattingIcon.CaretUp,
        'prefix',
        value => (value as number) > 10,
      ),
    ],
  };

  expect(getCellIcons(['blue'], 5, formatters).prefix).toEqual([]);
  expect(getCellIcons(['blue'], 50, formatters).prefix).toEqual([
    FormattingIcon.CaretUp,
  ]);
});

test('TableRenderer shows icons before and after the matching cell values', () => {
  const props = buildDefaultProps({
    data: TAGGED_COUNT_DATA,
    vals: ['value'],
    tableOptions: {
      cellIconFormatters: {
        metric: [
          iconFormatter('circle', FormattingIcon.CaretUp, 'prefix'),
          iconFormatter('square', FormattingIcon.Close, 'suffix'),
        ],
      },
    },
  });
  renderWithTheme(<TableRenderer {...props} />);

  // two rows (blue, red) x one "circle" column and one "square" column
  expect(screen.getAllByTestId('formatting-icon-caretUp')).toHaveLength(2);
  expect(screen.getAllByTestId('formatting-icon-close')).toHaveLength(2);
  const prefixCell = screen
    .getAllByTestId('formatting-icon-caretUp')[0]
    .closest('td')!;
  expect(prefixCell.firstElementChild).toContainElement(
    screen.getAllByTestId('formatting-icon-caretUp')[0],
  );
  const suffixCell = screen
    .getAllByTestId('formatting-icon-close')[0]
    .closest('td')!;
  expect(suffixCell.lastElementChild).toContainElement(
    screen.getAllByTestId('formatting-icon-close')[0],
  );
});

test('TableRenderer renders no icons without icon formatters', () => {
  const props = buildDefaultProps({ data: TAGGED_COUNT_DATA, vals: ['value'] });
  const { container } = renderWithTheme(<TableRenderer {...props} />);

  expect(container.querySelector('.pvtFormattingIcon')).toBeNull();
});
