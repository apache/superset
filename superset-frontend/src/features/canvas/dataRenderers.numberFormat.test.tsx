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
import { render, screen } from 'spec/helpers/testing-library';
import CanvasGrid, { emptyScopeValues } from './CanvasGrid';
import { registerBuiltinRenderers } from './builtinRenderers';
import { CanvasDefinitionResult, CanvasSettings } from './types';
import type { CanvasLayout } from './useCanvasLayout';

/** Sales whose decimals differ row to row, and a whole-number count. */
const ROWS = [
  { customer: 'Euro Shopping Channel', sales: 912294.11, orders: 26 },
  { customer: 'La Rochelle Gifts', sales: 180124.9, orders: 17 },
  { customer: 'Corporate Gift Ideas Co.', sales: 149882.5, orders: 14 },
  { customer: 'Mini Gifts Distributors Ltd.', sales: 654858.06, orders: 25 },
];

jest.mock('./useWidgetRows', () => ({
  ...jest.requireActual('./useWidgetRows'),
  useWidgetRows: () => ({
    rows: [
      { customer: 'Euro Shopping Channel', sales: 912294.11, orders: 26 },
      { customer: 'La Rochelle Gifts', sales: 180124.9, orders: 17 },
      { customer: 'Corporate Gift Ideas Co.', sales: 149882.5, orders: 14 },
      {
        customer: 'Mini Gifts Distributors Ltd.',
        sales: 654858.06,
        orders: 25,
      },
    ],
    loading: false,
    query: 'SELECT customer, sales, orders FROM sales',
    language: 'sql',
    datasource: '13__table',
  }),
}));

const settings: CanvasSettings = {
  refresh: { interval: 0, stagger: 0, exempt: [] },
  colors: { labelColors: {} },
  display: { showTimestamps: false },
  crossFilters: { enabled: true },
};

const placements = { table: { col: 1, row: 1, colSpan: 24, rowSpan: 6 } };

const result: CanvasDefinitionResult = {
  version: 1,
  revision: 1,
  definition: {
    version: 1,
    root: {
      layout: { columns: 24, gap: 16, rowUnit: 40 },
      children: ['table'],
    },
    nodes: {
      table: {
        widgetType: 'ag-grid-table',
        schemaVersion: 1,
        props: {
          dataBinding: { datasetId: 13 },
          columnDefs: [
            { field: 'customer', headerName: 'Customer' },
            { field: 'sales', headerName: 'Sales' },
            { field: 'orders', headerName: 'Orders' },
          ],
        },
        layout: {},
      },
    },
    interactions: { filters: {}, crossFilters: {}, customizations: {} },
    settings,
  },
  filterScopes: {},
  crossFilterScopes: {},
  customizationScopes: {},
  eventScopes: {},
  placements,
  layouts: placements,
  childOrder: { root: ['table'] },
  widgetTypes: { table: 'ag-grid-table' },
  gridColumns: {},
  layoutConstraints: {},
  canEdit: false,
};

const layout: CanvasLayout = {
  placements: result.placements,
  layouts: result.layouts,
  childOrder: result.childOrder,
  layoutConstraints: result.layoutConstraints,
  revision: result.revision,
  saving: false,
  place: jest.fn(),
  move: jest.fn(),
  swap: jest.fn(),
  filterScopes: {},
  crossFilterScopes: {},
  customizationScopes: {},
  eventScopes: {},
  remove: jest.fn(),
  removed: new Set<string>(),
  dismissError: jest.fn(),
  adopt: jest.fn(),
};

const renderTable = () => {
  registerBuiltinRenderers();
  return render(
    <CanvasGrid
      canvasId={1}
      result={result}
      values={emptyScopeValues()}
      onValueChange={jest.fn()}
      layout={layout}
      editable={false}
    />,
    { useRedux: true, useRouter: true },
  );
};

test('a decimal column keeps the same decimals on every row', async () => {
  // Formatting each cell on its own drops trailing zeros per value, so a
  // money column reads `180,124.9` next to `912,294.11`.
  renderTable();

  expect(await screen.findByText('912,294.11')).toBeInTheDocument();
  ROWS.forEach(({ sales }) => {
    expect(
      screen.getByText(
        sales.toLocaleString('en-US', {
          minimumFractionDigits: 2,
          maximumFractionDigits: 2,
        }),
      ),
    ).toBeInTheDocument();
  });
});

test('a whole-number column keeps no decimals', async () => {
  renderTable();

  expect(await screen.findByText('26')).toBeInTheDocument();
  ROWS.forEach(({ orders }) => {
    expect(screen.getByText(String(orders))).toBeInTheDocument();
  });
});
