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
import { fireEvent, render, screen, waitFor } from '@superset-ui/core/spec';
import CustomHeader from '../src/AgGridTable/components/CustomHeader';
import { CustomHeaderParams } from '../src/types';

const renderHeader = () => {
  const filterGui = document.createElement('div');
  const input = document.createElement('input');
  input.setAttribute('aria-label', 'Filter value');
  filterGui.appendChild(input);

  const column = {
    getColId: () => 'name',
    getColDef: () => ({}),
    getUserProvidedColDef: () => ({}),
    isFilterActive: () => false,
  };
  const api = {
    getColumnFilterInstance: jest.fn().mockResolvedValue({ eGui: filterGui }),
  };
  const props = {
    displayName: 'Name',
    enableSorting: true,
    setSort: jest.fn(),
    context: { initialSortState: [], onColumnHeaderClicked: jest.fn() },
    column,
    api,
  } as unknown as CustomHeaderParams;

  render(<CustomHeader {...props} />);
  return { input };
};

test('Escape from the filter input closes the filter and refocuses its trigger', async () => {
  const { input } = renderHeader();
  const trigger = screen.getByRole('button', { name: 'Filter' });

  fireEvent.click(trigger);
  await waitFor(() =>
    expect(screen.getByLabelText('Filter value')).toBeInTheDocument(),
  );
  expect(trigger).toHaveAttribute('aria-expanded', 'true');
  input.focus();
  expect(input).toHaveFocus();

  fireEvent.keyDown(input, { key: 'Escape' });

  expect(screen.queryByLabelText('Filter value')).not.toBeInTheDocument();
  expect(trigger).toHaveAttribute('aria-expanded', 'false');
  expect(trigger).toHaveFocus();
});
