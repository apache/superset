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

import { GenericDataType } from '@apache-superset/core/common';
import type { CanvasRendererProps } from 'src/core/canvas/types';
import { render, screen } from 'spec/helpers/testing-library';
import type { PlacementData } from './echarts/chartData';
import { TableRenderer } from './dataRenderers';

const mockData: PlacementData = {
  rows: [
    { revenue: 10032628.85, year: 2024 },
    { revenue: null, year: 2025 },
  ],
  fields: {
    revenue: {
      role: 'metric',
      d3format: ',.2f',
      currency: { symbol: 'EUR', symbolPosition: 'suffix' },
    },
  },
};
jest.mock('./useWidgetRows', () => ({
  ...jest.requireActual('./useWidgetRows'),
  useWidgetRows: () => ({ ...mockData, loading: false }),
}));
const widget = {
  canvasId: 1,
  nodeId: 'table',
  widgetType: 'ag-grid-table',
  props: { dataBinding: { metrics: ['revenue'] } },
  filters: [],
  crossFilters: [],
  refreshKey: 0,
} as unknown as CanvasRendererProps;

test('table cells inherit saved currency without formatting dimensions or nulls', () => {
  const { rerender } = render(<TableRenderer {...widget} />, {
    useRedux: true,
  });
  expect(screen.getByText('10,032,628.85 €')).toBeInTheDocument();
  expect(screen.getByText('2,024')).toBeInTheDocument();
  mockData.fields = undefined;
  rerender(<TableRenderer {...widget} />);
  expect(screen.getByText('10M')).toBeInTheDocument();
});

test('a migrated table preserves legacy formatting despite saved formats', () => {
  mockData.fields = {
    revenue: { role: 'metric', d3format: ',.2f', currency: { symbol: 'EUR' } },
  };
  render(
    <TableRenderer
      {...widget}
      props={{ ...widget.props, inheritMetricFormats: false }}
    />,
    { useRedux: true },
  );
  expect(screen.getByText('10M')).toBeInTheDocument();
  expect(screen.getByText('2,024')).toBeInTheDocument();
});

test('table format defaults apply to metrics and per-column formats override them', () => {
  mockData.rows = [{ revenue: 10032628.85, budget: 1200000, year: 2024 }];
  mockData.fields = {
    revenue: { role: 'metric', currency: { symbol: 'EUR' }, d3format: ',.2f' },
  };
  render(
    <TableRenderer
      {...widget}
      props={{
        dataBinding: { metrics: ['revenue', 'budget'], dimensions: ['year'] },
        numberFormat: '.2s',
        currencyFormat: { symbol: 'USD', symbolPosition: 'prefix' },
        columnDefs: [
          {
            field: 'revenue',
            numberFormat: ',.2f',
            currencyFormat: { symbol: 'EUR', symbolPosition: 'suffix' },
          },
          { field: 'budget' },
          { field: 'year' },
        ],
      }}
    />,
    { useRedux: true },
  );
  expect(screen.getByText('10,032,628.85 €')).toBeInTheDocument();
  expect(screen.getByText('$ 1.2M')).toBeInTheDocument();
  expect(screen.getByText('2,024')).toBeInTheDocument();
});

test('an explicit column format can format a numeric dimension but leaves text untouched', () => {
  mockData.rows = [
    { amount: 10032628.85 },
    { amount: 'not numeric' },
    { amount: null },
  ];
  mockData.fields = undefined;
  render(
    <TableRenderer
      {...widget}
      props={{
        dataBinding: { metrics: [] },
        columnDefs: [{ field: 'amount', numberFormat: '$.2s' }],
      }}
    />,
    { useRedux: true },
  );
  expect(screen.getByText('$10M')).toBeInTheDocument();
  expect(screen.getByText('not numeric')).toBeInTheDocument();
});

test.each([undefined, null])(
  'column currency %p distinguishes inheritance from opt-out',
  currencyFormat => {
    mockData.rows = [{ revenue: 1200000, count: 1200000 }];
    mockData.fields = {
      count: { role: 'metric', d3format: ',.0f', currency: { symbol: 'EUR' } },
    };
    render(
      <TableRenderer
        {...widget}
        props={{
          dataBinding: { metrics: ['revenue', 'count'] },
          numberFormat: '.2s',
          currencyFormat: { symbol: 'USD', symbolPosition: 'prefix' },
          columnDefs: [
            { field: 'revenue' },
            { field: 'count', numberFormat: ',.0f', currencyFormat },
          ],
        }}
      />,
      { useRedux: true },
    );
    expect(screen.getByText('$ 1.2M')).toBeInTheDocument();
    expect(
      screen.getByText(currencyFormat === null ? '1,200,000' : '$ 1,200,000'),
    ).toBeInTheDocument();
  },
);

test('version-four migrated table props preserve neutral displays', () => {
  mockData.rows = [{ revenue: 1200000, month: '2003-01' }];
  mockData.fields = {
    revenue: { role: 'metric', currency: { symbol: 'USD' } },
  };
  // Shape produced by the migration chain: all formerly inert format keys removed.
  render(
    <TableRenderer
      {...widget}
      schemaVersion={4}
      props={{
        inheritMetricFormats: false,
        dataBinding: { metrics: ['revenue'] },
        columnDefs: [{ field: 'revenue', width: 120 }, { field: 'month' }],
      }}
    />,
    { useRedux: true },
  );
  expect(screen.getByText('1.2M')).toBeInTheDocument();
  expect(screen.getByText('2003-01')).toBeInTheDocument();
});

test('opt-in table date formatting uses UTC without changing row values or order', () => {
  mockData.rows = [
    { month: '2003-12', epoch: 0 },
    { month: '2004-01', epoch: 1072915200000 },
    { month: '2004-03-01T00:30:00+02:00', epoch: null },
    { month: 'not a date', epoch: null },
  ];
  mockData.fields = undefined;
  mockData.coltypes = {
    month: GenericDataType.Temporal,
    epoch: GenericDataType.Temporal,
  };
  const original = JSON.stringify(mockData.rows);
  render(
    <TableRenderer
      {...widget}
      props={{
        dataBinding: { metrics: [] },
        columnDefs: [
          { field: 'month', dateFormat: '%b %Y' },
          { field: 'epoch', dateFormat: '%Y-%m-%d', numberFormat: '$.2s' },
        ],
      }}
    />,
    { useRedux: true },
  );
  expect(
    screen
      .getAllByRole('row')
      .slice(1)
      .map(row => row.textContent),
  ).toEqual([
    'Dec 20031970-01-01',
    'Jan 20042004-01-01',
    'Feb 2004',
    'not a date',
  ]);
  expect(JSON.stringify(mockData.rows)).toBe(original);
});

test.each([undefined, null, ''])(
  'table date format %p preserves the existing temporal display',
  dateFormat => {
    mockData.rows = [{ month: '2003-01', epoch: 0 }];
    mockData.fields = undefined;
    mockData.coltypes = {
      month: GenericDataType.Temporal,
      epoch: GenericDataType.Temporal,
    };
    render(
      <TableRenderer
        {...widget}
        props={{
          dataBinding: { metrics: [] },
          columnDefs: [
            { field: 'month', dateFormat },
            { field: 'epoch', dateFormat, numberFormat: '$.2s' },
          ],
        }}
      />,
      { useRedux: true },
    );
    expect(screen.getByText('2003-01')).toBeInTheDocument();
    expect(screen.getByText('$0.0')).toBeInTheDocument();
  },
);

test.each([GenericDataType.Numeric, GenericDataType.String, undefined])(
  'dateFormat does not reinterpret non-temporal or untyped columns (%p)',
  type => {
    mockData.rows = [{ count: 2024, month: '2003-01' }];
    mockData.fields = undefined;
    mockData.coltypes =
      type === undefined ? undefined : { count: type, month: type };
    const props = {
      dataBinding: { metrics: [] },
      columnDefs: [
        { field: 'count', dateFormat: '%b %Y' },
        { field: 'month', dateFormat: '%b %Y' },
      ],
    };
    const { rerender } = render(<TableRenderer {...widget} props={props} />, {
      useRedux: true,
    });
    expect(screen.getByText('2,024')).toBeInTheDocument();
    expect(screen.getByText('2003-01')).toBeInTheDocument();
    mockData.coltypes = { month: GenericDataType.Temporal };
    rerender(<TableRenderer {...widget} props={props} />);
    expect(screen.getByText('Jan 2003')).toBeInTheDocument();
    expect(screen.getByText('2,024')).toBeInTheDocument();
  },
);
