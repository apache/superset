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
import { Preset, DatasourceType } from '@superset-ui/core';
import { GenericDataType } from '@apache-superset/core/common';
import fetchMock from 'fetch-mock';
import chartQueries from 'spec/fixtures/mockChartQueries';
import { dashboardLayout } from 'spec/fixtures/mockDashboardLayout';
import mockDatasource from 'spec/fixtures/mockDatasource';
import { buildNativeFilter } from 'spec/fixtures/mockNativeFilters';
import {
  render,
  screen,
  userEvent,
  waitFor,
} from 'spec/helpers/testing-library';
import { SelectFilterPlugin } from 'src/filters/components';
import { SelectFilterOperatorType } from 'src/filters/components/Select/types';
import FiltersConfigModal from './FiltersConfigModal';

const DISPLAY_COLUMN = 'Display column';

beforeAll(() => {
  new Preset({
    name: 'Filters',
    plugins: [new SelectFilterPlugin().configure({ key: 'filter_select' })],
  }).register();
});

beforeEach(() => {
  fetchMock.get('path:/api/v1/dataset/1', {
    id: 1,
    result: {
      id: 1,
      metrics: [],
      columns: ['state', 'state_name', 'country'].map((column_name, index) => ({
        column_name,
        id: index + 1,
        type_generic: GenericDataType.String,
        filterable: true,
      })),
      datasource_type: DatasourceType.Table,
      table_name: 'birth_names',
    },
  });
  fetchMock.get('glob:*/api/v1/dataset/?*', { result: [], count: 0 });
  fetchMock.post('glob:*/api/v1/chart/data', {
    result: [{ status: 'success', data: [], applied_filters: [] }],
  });
});

afterEach(() => {
  fetchMock.removeRoutes();
});

const renderModal = (controlValues: Record<string, unknown> = {}) => {
  const filter = buildNativeFilter('NATIVE_FILTER-1', 'state', []);
  const onSave = jest.fn();
  render(
    <FiltersConfigModal
      isOpen
      createNewOnOpen={false}
      onSave={onSave}
      onCancel={jest.fn()}
    />,
    {
      initialState: {
        datasources: { ...mockDatasource },
        charts: chartQueries,
        dashboardInfo: {
          metadata: {
            native_filter_configuration: [
              {
                ...filter,
                controlValues: { ...filter.controlValues, ...controlValues },
              },
            ],
          },
        },
        dashboardLayout,
      },
      useDnd: true,
      useRedux: true,
    },
  );
  return onSave;
};

const savedControlValues = async (onSave: jest.Mock) => {
  await userEvent.click(screen.getByRole('button', { name: /^save$/i }));
  await waitFor(() => expect(onSave).toHaveBeenCalled());
  return onSave.mock.calls[0][0].filterChanges.modified[0].controlValues;
};

const displayColumnPicker = () =>
  screen.findByRole('combobox', { name: DISPLAY_COLUMN });

test('saves the display column chosen for a Value filter', async () => {
  const onSave = renderModal();

  await userEvent.click(await displayColumnPicker());
  await userEvent.click(await screen.findByTitle('state_name'));

  expect(await savedControlValues(onSave)).toEqual(
    expect.objectContaining({ displayColumn: 'state_name' }),
  );
}, 30000);

test('does not offer the filter column as its own display column', async () => {
  renderModal();

  await userEvent.click(await displayColumnPicker());

  expect(await screen.findByTitle('state_name')).toBeInTheDocument();
  expect(screen.getByTitle('country')).toBeInTheDocument();
  // "state" is on screen once, as the value of the filter column's picker.
  expect(screen.getAllByTitle('state')).toHaveLength(1);
}, 30000);

test('shows the saved display column', async () => {
  renderModal({ displayColumn: 'state_name' });

  expect(await displayColumnPicker()).toBeInTheDocument();
  expect(await screen.findByTitle('state_name')).toBeInTheDocument();
}, 30000);

test('hides the display column for a text match', async () => {
  renderModal({
    displayColumn: 'state_name',
    operatorType: SelectFilterOperatorType.Contains,
  });

  expect(await screen.findByText('Match type')).toBeInTheDocument();
  expect(screen.queryByText(DISPLAY_COLUMN)).not.toBeInTheDocument();
}, 30000);
