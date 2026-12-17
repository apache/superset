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
import fetchMock from 'fetch-mock';
import type { CanvasRendererProps } from 'src/core/canvas/types';
import { render, screen } from 'spec/helpers/testing-library';
import { columnTitle, TableRenderer } from './dataRenderers';

const endpoint = 'glob:*/api/v1/canvas/7/placement/customers/data';
const widget = {
  canvasId: 7,
  nodeId: 'customers',
  props: { dataBinding: { datasetId: 13 } },
  filters: [],
  crossFilters: [],
  customizations: [],
  colors: { labelColors: {} },
  refreshKey: 0,
} as unknown as CanvasRendererProps;

beforeEach(() => {
  fetchMock.removeRoutes();
  fetchMock.clearHistory();
});

/** Exercise the real data hook and table rather than a mocked columns array. */
function table(
  rows: Record<string, unknown>[],
  props: Record<string, unknown> = {},
) {
  fetchMock.post(endpoint, { result: { datasets: [{ inline_data: rows }] } });
  return render(
    <TableRenderer {...widget} props={{ ...widget.props, ...props }} />,
    { useRedux: true, useRouter: true },
  );
}

test.each([
  ['customer_name', 'Customer name'],
  ['order-id', 'order-id'],
  ['revenue-cost', 'revenue-cost'],
  ['customer_id', 'Customer ID'],
  ['api_key', 'API key'],
  ['total_usd', 'Total USD'],
  ['ip_address', 'IP address'],
  ['user_uuid', 'User UUID'],
  ['url', 'URL'],
  ['sku_kpi_utm', 'SKU KPI UTM'],
  ['line_2_total', 'Line 2 total'],
  ['count', 'Count'],
  ['URL_path', 'URL_path'],
  ['customerName', 'customerName'],
  ['Customer Name', 'Customer Name'],
  ['sum(amount)', 'sum(amount)'],
  ['customer__name', 'customer__name'],
  ['客户_名称', '客户_名称'],
  ['café_nom', 'café_nom'],
  ['123_name', '123_name'],
])('renders %s as %s without rebinding the value', async (field, expected) => {
  table([{ [field]: 'Ada' }]);
  expect(
    await screen.findByRole('columnheader', { name: expected }),
  ).toBeInTheDocument();
  expect(screen.getByRole('cell', { name: 'Ada' })).toBeInTheDocument();
});

test.each([
  ['MRR', 'MRR'],
  ['customer_name', 'customer_name'],
  ['Kundenname', 'Kundenname'],
  ['', 'Customer name'],
])(
  'preserves explicit header %j (empty names retain fallback)',
  async (headerName, expected) => {
    table([{ customer_name: 'Ada' }], {
      columnDefs: [{ field: 'customer_name', headerName }],
    });
    expect(
      await screen.findByRole('columnheader', { name: expected }),
    ).toBeInTheDocument();
    expect(screen.getByRole('cell', { name: 'Ada' })).toBeInTheDocument();
  },
);

test('preserves a deliberately authored ad-hoc metric alias', async () => {
  table([{ sales_total: 123 }], {
    dataBinding: {
      datasetId: 13,
      metrics: [
        {
          label: 'sales_total',
          expressionType: 'SQL',
          sqlExpression: 'sum(sales)',
        },
      ],
    },
  });
  expect(
    await screen.findByRole('columnheader', { name: 'sales_total' }),
  ).toBeInTheDocument();
});

test('columnDefs still select and order the original field keys', async () => {
  table(
    [{ customer_name: 'Ada', country_code: 'GB', unused_field: 'hidden' }],
    {
      columnDefs: [
        { field: 'country_code' },
        { field: 'customer_name', headerName: 'Customer' },
      ],
    },
  );
  await screen.findByRole('columnheader', { name: 'Customer' });
  expect(
    screen.getAllByRole('columnheader').map(header => header.textContent),
  ).toEqual(['Country code', 'Customer']);
  expect(screen.getAllByRole('cell').map(cell => cell.textContent)).toEqual([
    'GB',
    'Ada',
  ]);
  expect(screen.queryByText('hidden')).not.toBeInTheDocument();
});

test.each([
  ['Custom', 'Customer display name', 'Custom'],
  [undefined, 'Customer display name', 'Customer display name'],
  [undefined, undefined, 'Customer name'],
])(
  'column title precedence: header %j and verbose name %j',
  (header, verbose, expected) => {
    expect(columnTitle('customer_name', header, new Set(), verbose)).toBe(
      expected,
    );
  },
);

test('a genuine verbose name precedes an ad-hoc alias, with no metadata fallback invented', () => {
  const authored = new Set(['sales_total']);
  expect(columnTitle('sales_total', undefined, authored, 'Net sales')).toBe(
    'Net sales',
  );
  expect(columnTitle('sales_total', undefined, authored)).toBe('sales_total');
  expect(columnTitle('sales_total', undefined, new Set())).toBe('Sales total');
});
