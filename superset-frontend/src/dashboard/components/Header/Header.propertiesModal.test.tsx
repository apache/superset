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
// Imported first: loading this before 'spec/helpers/testing-library' or
// '@superset-ui/core' ensures mockAntdWithDesktopBreakpoint is defined
// before anything transitively requires (and thus mocks) 'antd'.
import { mockAntdWithDesktopBreakpoint } from 'spec/helpers/mobileTestUtils';
import fetchMock from 'fetch-mock';
import { act, screen, userEvent } from '@superset-ui/core/spec';
import { render, createStore } from 'spec/helpers/testing-library';
import reducerIndex from 'spec/helpers/reducerIndex';
import { useUnsavedChangesPrompt } from 'src/hooks/useUnsavedChangesPrompt';
import {
  useDashboardInfoStore,
  useDashboardLayoutStore,
  useDashboardStateStore,
} from 'src/dashboard/stores';
import { openPropertiesModal } from 'src/dashboard/stores/dashboardState/actions';
import type { DashboardInfo } from 'src/dashboard/types';
import Header from '.';
import { DASHBOARD_HEADER_ID } from '../../util/constants';

jest.mock('antd', () => mockAntdWithDesktopBreakpoint());
jest.mock('src/dashboard/util/isEmbedded', () => ({
  isEmbedded: () => false,
}));
jest.mock('src/hooks/useUnsavedChangesPrompt', () => ({
  useUnsavedChangesPrompt: jest.fn(),
}));
jest.mock('src/dashboard/contexts/AutoRefreshContext', () => ({
  useAutoRefreshContext: () => ({
    startAutoRefresh: jest.fn(),
    endAutoRefresh: jest.fn(),
    setRefreshInFlight: jest.fn(),
  }),
}));
jest.mock('src/dashboard/hooks/useRealTimeDashboard', () => ({
  useRealTimeDashboard: () => ({
    isPaused: false,
    setStatus: jest.fn(),
    setPaused: jest.fn(),
    setPausedByTab: jest.fn(),
    recordSuccess: jest.fn(),
    recordError: jest.fn(),
    setFetchStartTime: jest.fn(),
  }),
}));
jest.mock('src/dashboard/hooks/useAutoRefreshTabPause', () => ({
  useAutoRefreshTabPause: jest.fn(),
}));
jest.mock('src/dashboard/components/PropertiesModal', () => ({
  __esModule: true,
  default: ({ initialSection }: { initialSection?: string }) => (
    <div
      data-test="mock-properties-modal"
      data-section={initialSection ?? 'default'}
    />
  ),
}));

fetchMock.get('glob:*/csstemplateasyncmodelview/api/read', {});
fetchMock.post('glob:*/log/?*', {});

const dashboardInfo = {
  id: 1,
  dash_edit_perm: true,
  dash_save_perm: true,
  dash_share_perm: false,
  userId: '1',
  metadata: {},
  common: { conf: {} },
  editors: [],
};

const reduxState = {
  user: {
    email: 'admin@test.com',
    firstName: 'admin',
    lastName: 'admin',
    permissions: {},
    roles: { Admin: [['menu_access', 'Manage']] },
    userId: 1,
    username: 'admin',
  },
  charts: {},
};

function setup(editMode: boolean) {
  useDashboardInfoStore.setState({
    dashboardInfo: dashboardInfo as unknown as DashboardInfo,
  });
  useDashboardStateStore.setState({
    sliceIds: [],
    expandedSlices: {},
    refreshFrequency: 0,
    isStarred: false,
    isPublished: false,
    hasUnsavedChanges: false,
    maxUndoHistoryExceeded: false,
    propertiesModalSection: null,
    editMode,
  });
  useDashboardLayoutStore.setState({
    layout: {
      [DASHBOARD_HEADER_ID]: {
        id: DASHBOARD_HEADER_ID,
        type: 'HEADER',
        children: [],
        meta: { text: 'Dashboard Title' },
      },
    },
  });
  useDashboardLayoutStore.temporal.getState().clear();
  const store = createStore(reduxState, reducerIndex);
  render(
    <div className="dashboard">
      <Header />
    </div>,
    { useRedux: true, useTheme: true, useRouter: true, store },
  );
}

beforeEach(() => {
  (useUnsavedChangesPrompt as jest.Mock).mockReturnValue({
    showModal: false,
    setShowModal: jest.fn(),
    handleConfirmNavigation: jest.fn(),
    handleSaveAndCloseModal: jest.fn(),
  });
});

test('a properties request from view mode enters edit mode and opens the properties at that section', async () => {
  setup(false);
  expect(screen.queryByTestId('mock-properties-modal')).not.toBeInTheDocument();

  act(() => {
    openPropertiesModal('timeRangeLimits');
  });

  expect(await screen.findByTestId('mock-properties-modal')).toHaveAttribute(
    'data-section',
    'timeRangeLimits',
  );
  expect(useDashboardStateStore.getState().editMode).toBe(true);
  expect(useDashboardStateStore.getState().propertiesModalSection).toBeNull();
});

test('a properties request in edit mode opens the properties at that section', async () => {
  setup(true);

  act(() => {
    openPropertiesModal('timeRangeLimits');
  });

  expect(await screen.findByTestId('mock-properties-modal')).toHaveAttribute(
    'data-section',
    'timeRangeLimits',
  );
  expect(useDashboardStateStore.getState().editMode).toBe(true);
});

test('"Edit properties" still opens the properties on their default section', async () => {
  setup(true);

  await userEvent.click(screen.getByRole('img', { name: 'ellipsis' }));
  await userEvent.click(await screen.findByText('Edit properties'));

  expect(await screen.findByTestId('mock-properties-modal')).toHaveAttribute(
    'data-section',
    'default',
  );
});
