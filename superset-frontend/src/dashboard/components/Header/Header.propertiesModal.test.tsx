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
import { openPropertiesModal } from 'src/dashboard/actions/dashboardState';
import type { RootState } from 'src/dashboard/types';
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

const state = (editMode: boolean) => ({
  dashboardInfo: {
    id: 1,
    dash_edit_perm: true,
    dash_save_perm: true,
    dash_share_perm: false,
    userId: '1',
    metadata: {},
    common: { conf: {} },
    editors: [],
  },
  user: {
    email: 'admin@test.com',
    firstName: 'admin',
    lastName: 'admin',
    permissions: {},
    roles: { Admin: [['menu_access', 'Manage']] },
    userId: 1,
    username: 'admin',
  },
  dashboardState: {
    sliceIds: [],
    expandedSlices: {},
    refreshFrequency: 0,
    css: '',
    isStarred: false,
    isPublished: false,
    hasUnsavedChanges: false,
    maxUndoHistoryExceeded: false,
    editMode,
  },
  charts: {},
  dashboardLayout: {
    present: { [DASHBOARD_HEADER_ID]: { meta: { text: 'Dashboard Title' } } },
    past: [],
    future: [],
  },
});

function setup(editMode: boolean) {
  const store = createStore(state(editMode), reducerIndex);
  render(
    <div className="dashboard">
      <Header />
    </div>,
    { useRedux: true, useTheme: true, useRouter: true, store },
  );
  return {
    dispatch: store.dispatch,
    dashboardState: () =>
      (store.getState() as unknown as RootState).dashboardState,
  };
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
  const { dispatch, dashboardState } = setup(false);
  expect(screen.queryByTestId('mock-properties-modal')).not.toBeInTheDocument();

  act(() => {
    dispatch(openPropertiesModal('timeRangeLimits'));
  });

  expect(await screen.findByTestId('mock-properties-modal')).toHaveAttribute(
    'data-section',
    'timeRangeLimits',
  );
  expect(dashboardState().editMode).toBe(true);
  expect(dashboardState().propertiesModalSection).toBeNull();
});

test('a properties request in edit mode opens the properties at that section', async () => {
  const { dispatch, dashboardState } = setup(true);

  act(() => {
    dispatch(openPropertiesModal('timeRangeLimits'));
  });

  expect(await screen.findByTestId('mock-properties-modal')).toHaveAttribute(
    'data-section',
    'timeRangeLimits',
  );
  expect(dashboardState().editMode).toBe(true);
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
