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
import { VizType } from '@superset-ui/core';
import { createStore, render, screen } from 'spec/helpers/testing-library';
import reducerIndex from 'spec/helpers/reducerIndex';
import ExploreChartPanel, { ExploreChartPanelProps } from './index';

// Stands in for the chart's <section>, which is named by sliceName.
jest.mock('src/components/Chart/ChartContainer', () => ({
  __esModule: true,
  default: ({ sliceName }: { sliceName?: string }) => (
    <section aria-label={sliceName} />
  ),
}));
jest.mock('./useResizeDetectorByObserver', () => {
  const panelSize = { ref: { current: null }, width: 800, height: 400 };
  return { __esModule: true, default: () => panelSize };
});

const formData = {
  viz_type: VizType.Table,
  datasource: '1__table',
};

// Every prop except sliceName keeps its identity across renders, so a rename
// is the only change the panel sees.
const datasource = {
  type: 'table',
  columns: [],
  metrics: [],
  verbose_map: {},
} as unknown as ExploreChartPanelProps['datasource'];
const chart = {
  id: 1,
  chartStatus: 'rendered',
  latestQueryFormData: formData,
  queriesResponse: [],
} as unknown as ExploreChartPanelProps['chart'];
const actions = {
  setForceQuery: jest.fn(),
  postChartFormData: jest.fn(),
  updateQueryFormData: jest.fn(),
  setControlValue: jest.fn(),
};

const renderPanel = (sliceName: string) => (
  <ExploreChartPanel
    can_overwrite={false}
    can_download={false}
    containerId="slice-name-test"
    isStarred={false}
    vizType={VizType.Table}
    sliceName={sliceName}
    datasource={datasource}
    form_data={formData}
    chart={chart}
    actions={actions}
  />
);

test('renaming the chart updates the accessible name of the chart region', () => {
  // A fixed store: the default wrapper builds a new one on every render.
  const { rerender } = render(renderPanel('Original name'), {
    store: createStore({}, reducerIndex),
  });
  expect(
    screen.getByRole('region', { name: 'Original name' }),
  ).toBeInTheDocument();

  rerender(renderPanel('Renamed chart'));

  expect(
    screen.getByRole('region', { name: 'Renamed chart' }),
  ).toBeInTheDocument();
  expect(
    screen.queryByRole('region', { name: 'Original name' }),
  ).not.toBeInTheDocument();
});
