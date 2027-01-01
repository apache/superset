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
import type { ComponentProps } from 'react';
import { screen, userEvent, waitFor } from 'spec/helpers/testing-library';
import {
  chartDataCalls,
  checked,
  clearServer,
  mockIsFeatureEnabled,
  registerCharts,
  RENDERED,
  renderExplore,
  resetServer,
  restoreUnsavedPrompt,
  settle,
  state,
} from './ExploreViewContainer.timeRangeLimits.testHelpers';

const mockPanelRenders = jest.fn();

jest.mock('../ExploreChartPanel', () => {
  const { default: ExploreChartPanel } = jest.requireActual(
    '../ExploreChartPanel',
  );
  return {
    __esModule: true,
    default: (props: ComponentProps<typeof ExploreChartPanel>) => {
      mockPanelRenders();
      return <ExploreChartPanel {...props} />;
    },
  };
});

jest.mock(
  'src/explore/components/controls/LayerConfigsControl/LayerConfigsControl',
  () => () => null,
);

jest.mock('@superset-ui/core', () => ({
  __esModule: true,
  ...jest.requireActual('@superset-ui/core'),
  isMatrixifyEnabled: jest.fn(() => false),
  isFeatureEnabled: jest.fn(),
}));

jest.mock(
  'src/explore/components/ExploreChartPanel/useResizeDetectorByObserver',
  () => ({
    __esModule: true,
    default: () => ({ height: 100, width: 100 }),
  }),
);

beforeAll(() => {
  registerCharts();
});

beforeEach(() => {
  resetServer();
  mockPanelRenders.mockClear();
});

afterEach(() => {
  clearServer();
  restoreUnsavedPrompt();
});

const collapseDataPanelRenders = async () => {
  const renders = mockPanelRenders.mock.calls.length;
  await userEvent.click(
    screen.getByRole('button', { name: 'Collapse Datasource panel' }),
  );
  expect(
    await screen.findByRole('button', { name: 'Open Datasource tab' }),
  ).toBeInTheDocument();
  return mockPanelRenders.mock.calls.length - renders;
};

test('the chart panel does not re-render when Explore re-renders with the same inputs, limits off', async () => {
  mockIsFeatureEnabled.mockReturnValue(false);
  renderExplore(state({ limits: null, queriesResponse: RENDERED }));
  await waitFor(() => expect(chartDataCalls()).toBe(1));
  await settle();

  expect(await collapseDataPanelRenders()).toBe(0);
});

test('the chart panel does not re-render when Explore re-renders with the same inputs, limits on', async () => {
  renderExplore(state({ queriesResponse: RENDERED }));
  await checked();
  await waitFor(() => expect(chartDataCalls()).toBe(1));
  await settle();

  expect(await collapseDataPanelRenders()).toBe(0);
});
