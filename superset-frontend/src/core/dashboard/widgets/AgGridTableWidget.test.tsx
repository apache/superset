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

import { render, waitFor } from 'spec/helpers/testing-library';
import { ThemedAgGridReact } from '@superset-ui/core/components';
import DashboardProvider from '../DashboardProvider';
import AgGridTableWidget from './AgGridTableWidget';

jest.mock('@superset-ui/core/components/ThemedAgGridReact', () => ({
  ThemedAgGridReact: jest.fn(() => null),
}));

jest.mock('../chartData', () => ({
  fetchQueryData: jest.fn(async () => ({
    columns: ['name', 'count'],
    rows: [{ name: 'Example', count: 4 }],
  })),
}));

const provider = DashboardProvider.getInstance();

beforeEach(() => {
  provider.reset();
  jest.mocked(ThemedAgGridReact).mockClear();
});

test.each([undefined, []])(
  'derives visible columns when columnDefs is %p',
  async columnDefs => {
    const id = provider.addWidget(provider.getRoot().id, 0, {
      type: 'ag-grid-table',
      props: { dataBinding: { datasetId: 7 }, columnDefs },
    });
    render(<AgGridTableWidget nodeId={id} />);
    await waitFor(() =>
      expect(ThemedAgGridReact).toHaveBeenCalledWith(
        expect.objectContaining({
          columnDefs: [
            { field: 'name', headerName: 'name' },
            { field: 'count', headerName: 'count' },
          ],
          rowData: [{ name: 'Example', count: 4 }],
        }),
        expect.anything(),
      ),
    );
  },
);

test('preserves explicitly configured column order and headers', async () => {
  const columnDefs = [{ field: 'count', headerName: 'Total' }];
  const id = provider.addWidget(provider.getRoot().id, 0, {
    type: 'ag-grid-table',
    props: { dataBinding: { datasetId: 7 }, columnDefs },
  });
  render(<AgGridTableWidget nodeId={id} />);
  await waitFor(() =>
    expect(ThemedAgGridReact).toHaveBeenCalledWith(
      expect.objectContaining({ columnDefs }),
      expect.anything(),
    ),
  );
});
