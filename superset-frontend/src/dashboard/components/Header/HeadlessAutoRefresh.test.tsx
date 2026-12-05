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
import { render } from 'spec/helpers/testing-library';
import { AutoRefreshProvider } from 'src/dashboard/contexts/AutoRefreshContext';
import HeadlessAutoRefresh from './HeadlessAutoRefresh';

const mockUseHeaderAutoRefresh = jest.fn();

jest.mock('./useHeaderAutoRefresh', () => ({
  useHeaderAutoRefresh: (props: unknown) => {
    mockUseHeaderAutoRefresh(props);
    return {
      forceRefresh: jest.fn(),
      handlePauseToggle: jest.fn(),
      autoRefreshPauseOnInactiveTab: false,
      setPauseOnInactiveTab: jest.fn(),
    };
  },
}));

const initialState = {
  dashboardInfo: {
    id: 42,
    metadata: { timed_refresh_immune_slices: [7] },
    common: { conf: { DASHBOARD_AUTO_REFRESH_MODE: 'fetch' } },
  },
  dashboardState: {
    refreshFrequency: 30,
    sliceIds: [1, 2, 3],
  },
  charts: {
    1: { id: 1, chartUpdateStartTime: 0, chartUpdateEndTime: 0 },
    2: { id: 2, chartUpdateStartTime: 0, chartUpdateEndTime: 0 },
  },
};

beforeEach(() => {
  mockUseHeaderAutoRefresh.mockClear();
});

test('drives the auto-refresh hook from redux state without a header', () => {
  const { container } = render(
    <AutoRefreshProvider>
      <HeadlessAutoRefresh />
    </AutoRefreshProvider>,
    { useRedux: true, initialState },
  );

  // The component renders nothing but must still start the refresh timer.
  expect(container).toBeEmptyDOMElement();
  expect(mockUseHeaderAutoRefresh).toHaveBeenCalledTimes(1);
  expect(mockUseHeaderAutoRefresh).toHaveBeenCalledWith(
    expect.objectContaining({
      chartIds: [1, 2, 3],
      dashboardId: 42,
      refreshFrequency: 30,
      timedRefreshImmuneSlices: [7],
      autoRefreshMode: 'fetch',
      isLoading: false,
      onRefresh: expect.any(Function),
      setRefreshFrequency: expect.any(Function),
      logEvent: expect.any(Function),
    }),
  );
});

test('passes the redux refresh frequency through to the hook', () => {
  render(
    <AutoRefreshProvider>
      <HeadlessAutoRefresh />
    </AutoRefreshProvider>,
    {
      useRedux: true,
      initialState: {
        ...initialState,
        dashboardState: { ...initialState.dashboardState, refreshFrequency: 0 },
      },
    },
  );

  expect(mockUseHeaderAutoRefresh).toHaveBeenCalledWith(
    expect.objectContaining({ refreshFrequency: 0 }),
  );
});

test.each([true, false])(
  'prohibited headless policy respects enabled flag %s',
  enabled => {
    window.featureFlags = { AUTO_REFRESH_POLICY: enabled };
    render(<HeadlessAutoRefresh />, {
      useRedux: true,
      initialState: {
        ...initialState,
        dashboardInfo: {
          ...initialState.dashboardInfo,
          metadata: { auto_refresh_policy: { auto_refresh_allowed: false } },
        },
      },
    });
    expect(mockUseHeaderAutoRefresh).toHaveBeenCalledWith(
      expect.objectContaining({ refreshFrequency: enabled ? 0 : 30 }),
    );
    window.featureFlags = {};
  },
);

test.each([
  [true, { auto_refresh_allowed: true }, 0],
  [false, { auto_refresh_allowed: true }, 30],
  [true, undefined, 30],
])(
  'headless refresh under the administrator minimum with flag %s and policy %o runs %s',
  (enabled, policy, expected) => {
    window.featureFlags = { AUTO_REFRESH_POLICY: enabled };
    render(<HeadlessAutoRefresh />, {
      useRedux: true,
      initialState: {
        ...initialState,
        dashboardInfo: {
          ...initialState.dashboardInfo,
          metadata: { auto_refresh_policy: policy },
          common: {
            conf: {
              ...initialState.dashboardInfo.common.conf,
              SUPERSET_DASHBOARD_PERIODICAL_REFRESH_LIMIT: 300,
            },
          },
        },
      },
    });
    expect(mockUseHeaderAutoRefresh).toHaveBeenCalledWith(
      expect.objectContaining({ refreshFrequency: expected }),
    );
    window.featureFlags = {};
  },
);
