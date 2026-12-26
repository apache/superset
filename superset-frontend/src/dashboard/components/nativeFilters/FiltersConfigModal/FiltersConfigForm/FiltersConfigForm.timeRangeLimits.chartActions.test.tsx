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
import type { AnyAction } from 'redux';
import chartQueries, { sliceId } from 'spec/fixtures/mockChartQueries';
import { dashboardLayout } from 'spec/fixtures/mockDashboardLayout';
import mockDatasource from 'spec/fixtures/mockDatasource';
import reducerIndex from 'spec/helpers/reducerIndex';
import seedDashboardStores from 'spec/helpers/seedDashboardStores';
import { checkedTimeRanges } from 'spec/helpers/timeRangeCheck';
import {
  act,
  createStore,
  render,
  waitFor,
} from 'spec/helpers/testing-library';
import { CHART_RENDERING_SUCCEEDED } from 'src/components/Chart/chartAction';
import FiltersConfigModal from '../FiltersConfigModal';
import {
  MainPreset,
  mockServer,
  timeFilter,
} from './FiltersConfigForm.timeRangeLimits.testHelpers';

const SET_DATASOURCE = 'TEST_SET_CHART_DATASOURCE';

type ChartsState = Parameters<typeof reducerIndex.charts>[0];

const charts = (state: ChartsState, action: AnyAction) => {
  const next = reducerIndex.charts(state, action);
  if (action.type !== SET_DATASOURCE) {
    return next;
  }
  const chart = next[action.key];
  return {
    ...next,
    [action.key]: {
      ...chart,
      form_data: { ...chart.form_data, datasource: action.datasource },
    },
  };
};

beforeAll(() => {
  new MainPreset().register();
  fetchMock.mockGlobal();
});

beforeEach(() => {
  window.featureFlags = { TIME_RANGE_LIMITS: true };
});

afterEach(() => {
  fetchMock.clearHistory().removeRoutes();
  window.featureFlags = {};
});

const defaultChecks = () =>
  checkedTimeRanges().filter(timeRanges => timeRanges.includes('Last month'))
    .length;

const settle = () => new Promise(done => setTimeout(done, 500));

async function openModal() {
  mockServer();
  seedDashboardStores({
    dashboardLayout,
    dashboardState: { sliceIds: [sliceId] },
    dashboardInfo: {
      id: 1,
      metadata: {
        native_filter_configuration: [
          timeFilter('NATIVE_FILTER-T1', 'Last month'),
          timeFilter('NATIVE_FILTER-T2', 'Last month'),
        ],
        chart_customization_config: [],
      },
    },
  });
  const store = createStore(
    { datasources: { ...mockDatasource }, charts: chartQueries },
    { ...reducerIndex, charts },
  );
  render(
    <FiltersConfigModal
      isOpen
      initialFilterId="NATIVE_FILTER-T1"
      onSave={jest.fn()}
      onCancel={jest.fn()}
    />,
    { store, useDnd: true },
  );
  await waitFor(() => expect(defaultChecks()).toBeGreaterThan(0));
  await settle();
  return store;
}

test('chart state changes on the dashboard send no new default checks', async () => {
  const store = await openModal();
  const before = defaultChecks();

  for (let i = 0; i < 5; i += 1) {
    await act(async () => {
      store.dispatch({ type: CHART_RENDERING_SUCCEEDED, key: sliceId });
    });
  }
  await settle();

  expect(defaultChecks()).toBe(before);
});

test('a chart moving to another dataset checks the defaults again', async () => {
  const store = await openModal();
  const before = defaultChecks();

  await act(async () => {
    store.dispatch({
      type: SET_DATASOURCE,
      key: sliceId,
      datasource: '99__table',
    });
  });

  await waitFor(() => expect(defaultChecks()).toBeGreaterThan(before));
});
