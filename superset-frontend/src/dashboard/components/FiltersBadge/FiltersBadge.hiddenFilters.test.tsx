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
import { act, render, screen, userEvent } from 'spec/helpers/testing-library';
import {
  CHART_RENDERING_SUCCEEDED,
  CHART_UPDATE_SUCCEEDED,
} from 'src/components/Chart/chartAction';
import { FiltersBadge } from 'src/dashboard/components/FiltersBadge';
import { setupStore } from 'src/views/store';
import { stateWithNativeFilters } from 'spec/fixtures/mockStore';
import { sliceId } from 'spec/fixtures/mockChartQueries';

const HIDDEN_ID = 'NATIVE_FILTER-e7Q8zKixx';

const setup = ({
  canEdit = false,
  flag = true,
  onlyHidden = false,
  staleMetadataScopes = false,
} = {}) => {
  window.featureFlags = { HIDDEN_NATIVE_FILTERS: flag };
  const { filters } = stateWithNativeFilters.nativeFilters;
  const config = Object.values(filters).map(filter => ({
    ...filter,
    hidden: filter.id === HIDDEN_ID,
    // A saved scope can be empty; the live scope in the store is what counts.
    ...(staleMetadataScopes ? { chartsInScope: [], tabsInScope: [] } : {}),
  }));
  const store = setupStore({
    disableDebugger: true,
    initialState: {
      ...stateWithNativeFilters,
      dataMask: {
        ...stateWithNativeFilters.dataMask,
        'NATIVE_FILTER-x9QPw0so1': {
          id: 'NATIVE_FILTER-x9QPw0so1',
          ownState: {},
          extraFormData: onlyHidden
            ? {}
            : { filters: [{ col: 'country_code', op: 'IN', val: ['US'] }] },
          filterState: onlyHidden ? {} : { value: ['US'] },
        },
      },
      dashboardInfo: {
        ...stateWithNativeFilters.dashboardInfo,
        dash_edit_perm: canEdit,
        metadata: {
          native_filter_configuration: config,
        },
      },
    },
  });
  store.dispatch({
    type: CHART_UPDATE_SUCCEEDED,
    key: sliceId,
    queriesResponse: [
      {
        status: 'success',
        applied_filters: [{ column: 'region' }, { column: 'country_code' }],
        rejected_filters: [],
      },
    ],
  });
  store.dispatch({ type: CHART_RENDERING_SUCCEEDED, key: sliceId });
  return render(<FiltersBadge chartId={sliceId} />, { store });
};

afterEach(() => {
  window.featureFlags = {};
});

test('viewers see hidden filters only as a count in the chart popover', async () => {
  setup();
  expect(await screen.findByTestId('applied-filter-count')).toHaveTextContent(
    '2',
  );
  await act(async () => {
    await userEvent.click(screen.getByRole('button', { name: /filters/i }));
  });
  expect(
    await screen.findByTestId('chart-hidden-filters-note'),
  ).toHaveTextContent('1 filter applied by the owner');
  expect(screen.getByText('Applied filters (2)')).toBeInTheDocument();
  expect(screen.queryByText(/region/)).not.toBeInTheDocument();
});

test('editors see every filter by name and no owner note', async () => {
  setup({ canEdit: true });
  expect(await screen.findByTestId('applied-filter-count')).toHaveTextContent(
    '2',
  );
  await act(async () => {
    await userEvent.click(screen.getByRole('button', { name: /filters/i }));
  });
  expect(await screen.findByText(/region/)).toBeInTheDocument();
  expect(screen.queryByTestId('chart-hidden-filters-note')).toBeNull();
});

test('with the flag off every filter shows for viewers', async () => {
  setup({ flag: false });
  expect(await screen.findByTestId('applied-filter-count')).toHaveTextContent(
    '2',
  );
});

test('a chart narrowed only by hidden filters shows a number and the owner note', async () => {
  setup({ onlyHidden: true });
  const trigger = await screen.findByRole('button', {
    name: 'Applied filters (1)',
  });
  expect(screen.getByTestId('applied-filter-count')).toHaveTextContent('1');
  await act(async () => {
    await userEvent.click(trigger);
  });
  expect(
    await screen.findByTestId('chart-hidden-filters-note'),
  ).toBeInTheDocument();
});

test('a hidden filter whose saved scope is empty still counts through its live scope', async () => {
  setup({ staleMetadataScopes: true });
  expect(await screen.findByTestId('applied-filter-count')).toHaveTextContent(
    '2',
  );
});
