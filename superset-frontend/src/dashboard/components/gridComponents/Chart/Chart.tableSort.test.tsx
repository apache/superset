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
import { configureStore } from '@reduxjs/toolkit';
import {
  fireEvent,
  render,
  screen,
  waitFor,
} from 'spec/helpers/testing-library';
import { VizType } from '@superset-ui/core';
import { GenericDataType } from '@apache-superset/core/common';
import TableChartPlugin from '@superset-ui/plugin-chart-table';
import reducerIndex from 'spec/helpers/reducerIndex';
import mockDatasource from 'spec/fixtures/mockDatasource';
import seedDashboardStores from 'spec/helpers/seedDashboardStores';
import { useDashboardStateStore } from 'src/dashboard/stores/dashboardState/useDashboardStateStore';
import { hasStatefulCharts } from 'src/dashboard/util/chartStateConverter';
import { refreshChart } from 'src/components/Chart/chartAction';
import setupPlugins from 'src/setup/setupPlugins';
import Chart from './Chart';

jest.mock('src/visualizations/presets/MainPreset', () => ({
  __esModule: true,
  default: class {
    register() {}
  },
}));

const CHART_ID = 42;
const DASHBOARD_ID = 111;
const DATASOURCE = '7__table';

const formData = {
  slice_id: CHART_ID,
  viz_type: VizType.Table,
  datasource: DATASOURCE,
  query_mode: 'aggregate',
  groupby: ['game'],
  metrics: ['sales'],
  order_desc: true,
};

const slices = {
  [CHART_ID]: {
    slice_id: CHART_ID,
    slice_name: 'Sales Revenue Report',
    viz_type: VizType.Table,
    form_data: formData,
    datasource: DATASOURCE,
  },
};

const createStore = ({
  chartStates = {},
  serverPagination = false,
  triggerQuery = false,
} = {}) => {
  const chartFormData = { ...formData, server_pagination: serverPagination };
  const preloadedState = {
    charts: {
      [CHART_ID]: {
        id: CHART_ID,
        chartAlert: null,
        chartStatus: 'rendered',
        triggerQuery,
        form_data: chartFormData,
        latestQueryFormData: chartFormData,
        queriesResponse: [
          {
            colnames: ['game', 'sales'],
            coltypes: [GenericDataType.String, GenericDataType.Numeric],
            data: [
              { game: 'Chess', sales: 30 },
              { game: 'Go', sales: 20 },
              { game: 'Backgammon', sales: 10 },
            ],
          },
          { data: [{ rowcount: 3 }] },
        ],
      },
    },
    sliceEntities: { slices },
    datasources: mockDatasource,
    dashboardState: { editMode: false, expandedSlices: {}, chartStates },
    dashboardInfo: {
      id: DASHBOARD_ID,
      common: { conf: { SUPERSET_WEBSERVER_TIMEOUT: 0, SQL_MAX_ROW: 666 } },
    },
  };
  seedDashboardStores(preloadedState);
  return configureStore({
    reducer: reducerIndex,
    preloadedState: preloadedState as never,
    middleware: getDefaultMiddleware =>
      getDefaultMiddleware({ serializableCheck: false, immutableCheck: false }),
  });
};

const renderChart = (store: ReturnType<typeof createStore>) =>
  render(
    <Chart
      id={CHART_ID}
      componentId="CHART-42"
      dashboardId={DASHBOARD_ID}
      width={600}
      height={400}
      sliceName="Sales Revenue Report"
      updateSliceName={jest.fn()}
      handleToggleFullSize={jest.fn()}
      isComponentVisible
      isInView
    />,
    { store, useRouter: true, useDnd: true },
  );

// the sticky table is hidden in jsdom, so getByRole doesn't find the rows
const findGames = async () => {
  await screen.findByText('Chess');
  return Array.from(
    document.querySelectorAll('tbody tr td:first-child'),
    cell => cell.textContent,
  );
};

beforeAll(() => {
  setupPlugins();
  new TableChartPlugin().configure({ key: VizType.Table }).register();
});

const getPermalinkChartStates = () =>
  hasStatefulCharts(slices)
    ? JSON.parse(JSON.stringify(useDashboardStateStore.getState().chartStates))
    : undefined;

test('a permalink keeps the column sort of a Table chart', async () => {
  const store = createStore();
  const { unmount } = renderChart(store);
  expect(await findGames()).toEqual(['Chess', 'Go', 'Backgammon']);

  fireEvent.click(screen.getByText('game'));
  expect(await findGames()).toEqual(['Go', 'Chess', 'Backgammon']);
  const chartStates = getPermalinkChartStates();
  unmount();

  renderChart(createStore({ chartStates }));
  expect(await findGames()).toEqual(['Go', 'Chess', 'Backgammon']);
});

test('a permalink has no column sort once the user clears it', async () => {
  const store = createStore();
  const { unmount } = renderChart(store);
  await findGames();

  // desc, asc, no sort
  fireEvent.click(screen.getByText('game'));
  fireEvent.click(screen.getByText('game'));
  expect(await findGames()).toEqual(['Backgammon', 'Chess', 'Go']);
  fireEvent.click(screen.getByText('game'));
  expect(await findGames()).toEqual(['Chess', 'Go', 'Backgammon']);
  const chartStates = getPermalinkChartStates();
  unmount();

  renderChart(createStore({ chartStates }));
  expect(await findGames()).toEqual(['Chess', 'Go', 'Backgammon']);
});

test('a permalink keeps the column sort of a server-paginated Table chart', async () => {
  const store = createStore({ serverPagination: true });
  const { unmount } = renderChart(store);
  await findGames();
  fireEvent.click(screen.getByText('game'));
  const chartStates = getPermalinkChartStates();
  unmount();

  fetchMock.post(
    'glob:*/api/v1/chart/data*',
    { result: [] },
    { name: 'chart-data' },
  );
  const restoredStore = createStore({
    chartStates,
    serverPagination: true,
    triggerQuery: true,
  });
  renderChart(restoredStore);
  await waitFor(() =>
    expect(fetchMock.callHistory.calls('chart-data')).toHaveLength(1),
  );
  await waitFor(() =>
    expect(restoredStore.getState().charts[CHART_ID].triggerQuery).toBe(false),
  );
  await restoredStore.dispatch(
    refreshChart(CHART_ID, true, DASHBOARD_ID) as never,
  );

  const calls = fetchMock.callHistory.calls('chart-data');
  expect(calls).toHaveLength(2);
  calls.forEach(({ options }) => {
    const { queries } = JSON.parse(String(options.body));
    expect(queries[0].orderby).toEqual([['game', false]]);
  });
});
