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
import {
  enableMobileConsumptionFlag,
  mockAntdWithDesktopBreakpoint,
  mockMobileMatchMedia,
} from 'spec/helpers/mobileTestUtils';
import * as redux from 'redux';
import { useUnsavedChangesPrompt } from 'src/hooks/useUnsavedChangesPrompt';
import { screen, userEvent, within, waitFor } from '@superset-ui/core/spec';
import { act } from '@testing-library/react';
import fetchMock from 'fetch-mock';
import {
  getExtensionsRegistry,
  JsonObject,
  SupersetClient,
} from '@superset-ui/core';
import setupCodeOverrides from 'src/setup/setupCodeOverrides';
import getUserName from 'src/utils/getUserName';
import { render, createStore } from 'spec/helpers/testing-library';
import reducerIndex from 'spec/helpers/reducerIndex';
import Header from '.';
import {
  useDashboardStateStore,
  useDashboardLayoutStore,
  useDashboardInfoStore,
  type DashboardStateStore,
} from 'src/dashboard/stores';
import type { DashboardInfo } from 'src/dashboard/types';
import { DASHBOARD_HEADER_ID, DASHBOARD_ROOT_ID } from '../../util/constants';
import { AutoRefreshStatus } from '../../types/autoRefresh';
import { chartUpdateSucceeded } from 'src/components/Chart/chartAction';

const mockHistoryReplace = jest.fn();
// Dashboards render top-level (not iframed) unless a test says otherwise.
const mockIsInIframe = jest.fn(() => false);
jest.mock('src/dashboard/util/isEmbedded', () => ({
  isEmbedded: () => mockIsInIframe(),
}));
jest.mock('react-router-dom', () => ({
  ...jest.requireActual('react-router-dom'),
  useHistory: () => ({
    replace: mockHistoryReplace,
  }),
  useLocation: jest.fn(() => ({
    pathname: '/dashboard',
    search: '?standalone=1',
    hash: '',
    state: undefined,
  })),
}));

const initialState = {
  dashboardInfo: {
    id: 1,
    dash_edit_perm: false,
    dash_save_perm: false,
    dash_share_perm: false,
    userId: '1',
    metadata: {},
    common: {
      conf: {
        DASHBOARD_AUTO_REFRESH_INTERVALS: [
          [0, "Don't refresh"],
          [10, '10 seconds'],
        ],
      },
    },
    changed_on_delta_humanized: '7 minutes ago',
    changed_by: {
      id: 3,
      first_name: 'John',
      last_name: 'Doe',
    },
    created_on_delta_humanized: '10 days ago',
    created_by: {
      id: 2,
      first_name: 'Kay',
      last_name: 'Mon',
    },
    editors: [{ id: 1, label: 'John Doe', type: 1 }],
  },
  user: {
    createdOn: '2021-04-27T18:12:38.952304',
    email: 'admin@test.com',
    firstName: 'admin',
    isActive: true,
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
    shouldPersistRefreshFrequency: false,
    css: '',
    isStarred: false,
    isPublished: false,
    hasUnsavedChanges: false,
    maxUndoHistoryExceeded: false,
    editMode: false,
    lastModifiedTime: 0,
  },
  charts: {},
  dashboardLayout: {
    present: {
      // A real dashboard layout always carries the root node; the undo guard
      // refuses to restore a snapshot without it.
      [DASHBOARD_ROOT_ID]: {
        id: DASHBOARD_ROOT_ID,
        type: 'ROOT',
        children: [DASHBOARD_HEADER_ID],
      },
      [DASHBOARD_HEADER_ID]: {
        meta: {
          text: 'Dashboard Title',
        },
      },
    },
    past: [],
    future: [],
  },
};

const editableState = {
  dashboardState: {
    ...initialState.dashboardState,
    editMode: true,
  },
  dashboardInfo: {
    ...initialState.dashboardInfo,
    dash_edit_perm: true,
    dash_save_perm: true,
  },
};

fetchMock.get('glob:*/csstemplateasyncmodelview/api/read', {});

// Header reads dashboardState/dashboardLayout/dashboardInfo from Zustand, so
// any test that renders it — including ones building their own Redux store —
// has to seed those stores from the same state object.
function seedHeaderStores(mergedState: JsonObject) {
  const ds = mergedState.dashboardState as
    | Partial<DashboardStateStore>
    | undefined;
  if (ds) {
    useDashboardStateStore.setState(ds);
  }
  const layoutPresent =
    (mergedState.dashboardLayout as any)?.present ??
    initialState.dashboardLayout.present;
  useDashboardLayoutStore.setState({ layout: layoutPresent });
  useDashboardInfoStore.setState({
    dashboardInfo: (mergedState.dashboardInfo ??
      {}) as unknown as DashboardInfo,
  });
  // Seeding the layout is not an undoable edit — clear the zundo history so
  // the undo/redo buttons start disabled.
  useDashboardLayoutStore.temporal.getState().clear();
}

function setup(overrideState: JsonObject = {}) {
  const mergedState = { ...initialState, ...overrideState };
  seedHeaderStores(mergedState);
  return render(
    <div className="dashboard">
      <Header />
    </div>,
    {
      useRedux: true,
      useTheme: true,
      initialState: mergedState,
    },
  );
}

async function openActionsDropdown() {
  const btn = screen.getByRole('img', { name: 'ellipsis' });
  await userEvent.click(btn);
  expect(await screen.findByTestId('header-actions-menu')).toBeInTheDocument();
}

const addSuccessToast = jest.fn();
const addDangerToast = jest.fn();
const addInfoToast = jest.fn(() => ({
  payload: { id: 'excel-export-progress' },
}));
const addWarningToast = jest.fn();
const onUndo = jest.fn();
const onRedo = jest.fn();
const setEditMode = jest.fn();
const fetchCharts = jest.fn();
const updateDashboardTitle = jest.fn();
const updateCss = jest.fn();
const onSave = jest.fn();
const setMaxUndoHistoryExceeded = jest.fn();
const maxUndoHistoryToast = jest.fn();
const logEvent = jest.fn();
const setRefreshFrequency = jest.fn();
const onRefresh = jest.fn();
const dashboardTitleChanged = jest.fn();
const startAutoRefresh = jest.fn();
const endAutoRefresh = jest.fn();
const setRefreshInFlight = jest.fn();
const setStatus = jest.fn();
const setFetchStartTime = jest.fn();
const recordSuccess = jest.fn();
const recordError = jest.fn();
const setPaused = jest.fn();
const setPausedByTab = jest.fn();

// Mock useBreakpoint to return desktop breakpoints (prevents mobile rendering)
jest.mock('antd', () => mockAntdWithDesktopBreakpoint());

jest.mock('src/hooks/useUnsavedChangesPrompt', () => ({
  useUnsavedChangesPrompt: jest.fn(),
}));

// Stub the save mutation so we can assert clicks fire .mutate exactly once
// without dispatching the underlying saveDashboardRequest thunk. Mock the
// submodule directly (not the barrel) to avoid re-evaluating queries/index,
// whose circular import with dashboardState breaks under jest.requireActual.
const mockSaveDashboardMutate = jest.fn();
jest.mock('src/dashboard/queries/useSaveDashboard/useSaveDashboard', () => ({
  useSaveDashboard: () => ({
    mutate: mockSaveDashboardMutate,
    mutateAsync: mockSaveDashboardMutate,
    isPending: false,
    reset: jest.fn(),
  }),
}));
// PublishedStatus publishes via the usePublishDashboard mutation hook.
const mockPublish = jest.fn();
jest.mock(
  'src/dashboard/queries/usePublishDashboard/usePublishDashboard',
  () => ({
    usePublishDashboard: () => ({ mutate: mockPublish }),
  }),
);
// Favoriting flows through the favorite query/mutation hooks. Mock the
// submodules directly (not the barrel) to avoid re-evaluating queries/index.
const mockUseFavoriteStatus = jest.fn((_id: number, _enabled?: boolean) => ({
  data: undefined,
}));
jest.mock('src/dashboard/queries/useFavoriteStatus/useFavoriteStatus', () => ({
  useFavoriteStatus: (id: number, enabled?: boolean) =>
    mockUseFavoriteStatus(id, enabled),
}));
const mockToggleFavorite = jest.fn();
jest.mock('src/dashboard/queries/useToggleFavorite/useToggleFavorite', () => ({
  useToggleFavorite: () => ({ mutate: mockToggleFavorite }),
}));
jest.mock('src/dashboard/contexts/AutoRefreshContext', () => ({
  useAutoRefreshContext: jest.fn(),
}));
jest.mock('src/dashboard/hooks/useRealTimeDashboard', () => ({
  useRealTimeDashboard: jest.fn(),
}));
jest.mock('src/dashboard/hooks/useAutoRefreshTabPause', () => ({
  useAutoRefreshTabPause: jest.fn(),
}));

const useAutoRefreshContextMock = jest.requireMock(
  'src/dashboard/contexts/AutoRefreshContext',
).useAutoRefreshContext as jest.Mock;
const useRealTimeDashboardMock = jest.requireMock(
  'src/dashboard/hooks/useRealTimeDashboard',
).useRealTimeDashboard as jest.Mock;
const useAutoRefreshTabPauseMock = jest.requireMock(
  'src/dashboard/hooks/useAutoRefreshTabPause',
).useAutoRefreshTabPause as jest.Mock;
beforeAll(() => {
  jest.spyOn(redux, 'bindActionCreators').mockImplementation(() => ({
    addSuccessToast,
    addDangerToast,
    addInfoToast,
    addWarningToast,
    onUndo,
    onRedo,
    setEditMode,
    fetchCharts,
    updateDashboardTitle,
    updateCss,
    onSave,
    setMaxUndoHistoryExceeded,
    maxUndoHistoryToast,
    logEvent,
    setRefreshFrequency,
    onRefresh,
    dashboardTitleChanged,
  }));
});

beforeEach(() => {
  jest.clearAllMocks();
  mockIsInIframe.mockReturnValue(false);
  const { useLocation } = jest.requireMock('react-router-dom');
  useLocation.mockReturnValue({
    pathname: '/dashboard',
    search: '?standalone=1',
    hash: '',
    state: undefined,
  });

  (useUnsavedChangesPrompt as jest.Mock).mockReturnValue({
    showModal: false,
    setShowModal: jest.fn(),
    handleConfirmNavigation: jest.fn(),
    handleSaveAndCloseModal: jest.fn(),
  });
  useAutoRefreshContextMock.mockReturnValue({
    startAutoRefresh,
    endAutoRefresh,
    setRefreshInFlight,
  });
  useRealTimeDashboardMock.mockReturnValue({
    isPaused: false,
    setStatus,
    setPaused,
    setPausedByTab,
    recordSuccess,
    recordError,
    setFetchStartTime,
  });
  useAutoRefreshTabPauseMock.mockImplementation(() => {});
  fetchCharts.mockImplementation(() => undefined);
  onRefresh.mockResolvedValue(undefined);

  window.history.pushState({}, 'Test page', '/dashboard?standalone=1');
});

test('should render', async () => {
  const { container } = setup();
  expect(container).toBeInTheDocument();
});

test('should render the title', async () => {
  setup();
  expect(screen.getByTestId('editable-title-input')).toHaveDisplayValue(
    'Dashboard Title',
  );
});

test('should render the title as a screen-reader page heading', () => {
  setup();
  expect(
    screen.getByRole('heading', { level: 1, name: 'Dashboard Title' }),
  ).toBeInTheDocument();
});

test('should render the editable title', async () => {
  setup(editableState);
  expect(screen.getByDisplayValue('Dashboard Title')).toBeInTheDocument();
});

test('should edit the title', async () => {
  setup(editableState);
  useDashboardStateStore.setState({ hasUnsavedChanges: false });
  const editableTitle = screen.getByDisplayValue('Dashboard Title');
  expect(useDashboardStateStore.getState().hasUnsavedChanges).toBe(false);
  await userEvent.click(editableTitle);
  await userEvent.clear(editableTitle);
  await userEvent.type(editableTitle, 'New Title');
  await userEvent.click(document.body);
  expect(useDashboardStateStore.getState().hasUnsavedChanges).toBe(true);
  expect(screen.getByDisplayValue('New Title')).toBeInTheDocument();
});

test('typing in the title enables Save immediately and commits once on blur', async () => {
  setup(editableState);
  useDashboardStateStore.setState({ hasUnsavedChanges: false });
  const editableTitle = screen.getByDisplayValue('Dashboard Title');
  // Title commits now route through the Zustand layout store.
  const titleSpy = jest.spyOn(
    useDashboardLayoutStore.getState(),
    'updateDashboardTitle',
  );
  await userEvent.click(editableTitle);
  await userEvent.clear(editableTitle);
  await userEvent.type(editableTitle, 'abcdef');
  // Save enables as soon as the title diverges (unsaved flagged on the store),
  // but the title isn't committed per keystroke.
  expect(useDashboardStateStore.getState().hasUnsavedChanges).toBe(true);
  expect(titleSpy).not.toHaveBeenCalled();
  // Commit by blurring
  await userEvent.click(document.body);
  expect(titleSpy).toHaveBeenCalledTimes(1);
  expect(titleSpy).toHaveBeenCalledWith('abcdef');
  titleSpy.mockRestore();
});

test('should render the "Draft" status', async () => {
  setup();
  expect(screen.getByText('Draft')).toBeInTheDocument();
});

test('should publish', async () => {
  const canEditState = {
    dashboardInfo: {
      ...initialState.dashboardInfo,
      dash_edit_perm: true,
      dash_save_perm: true,
    },
  };
  setup(canEditState);
  const draft = screen.getByText('Draft');
  expect(mockPublish).toHaveBeenCalledTimes(0);
  await userEvent.click(draft);
  expect(mockPublish).toHaveBeenCalledWith(true);
});

test('should render metadata', async () => {
  setup();
  expect(
    screen.getByText(getUserName(initialState.dashboardInfo.created_by)),
  ).toBeInTheDocument();
  expect(
    screen.getByText(initialState.dashboardInfo.changed_on_delta_humanized),
  ).toBeInTheDocument();
});

// Pushes a real layout change so the zundo temporal store records a past
// state, then re-renders are flushed via act().
function createLayoutHistory() {
  act(() => {
    useDashboardLayoutStore.getState().updateComponents({
      [DASHBOARD_HEADER_ID]: {
        id: DASHBOARD_HEADER_ID,
        type: 'HEADER',
        children: [],
        meta: { text: 'Edited Title' },
      },
    });
  });
}

test('should render the "Undo" action as disabled', async () => {
  setup(editableState);
  expect(screen.getByTestId('undo-action').parentElement).toBeDisabled();
});

test('should undo when past actions exist', async () => {
  setup(editableState);
  createLayoutHistory();
  const undo = screen.getByTestId('undo-action');

  expect(undo.parentElement).toBeEnabled();
  expect(useDashboardLayoutStore.temporal.getState().pastStates).toHaveLength(
    1,
  );

  await userEvent.click(undo);
  // The zundo undo popped the past state.
  expect(useDashboardLayoutStore.temporal.getState().pastStates).toHaveLength(
    0,
  );
});

test('undo does not clear unsaved changes flagged by non-layout edits', async () => {
  setup(editableState);
  createLayoutHistory();
  // A non-layout edit (theme/properties) marks the dashboard dirty.
  useDashboardStateStore.setState({ hasUnsavedChanges: true });

  await userEvent.click(screen.getByTestId('undo-action'));

  // Layout history is rewound, but the non-layout dirty flag must survive.
  expect(useDashboardLayoutStore.temporal.getState().pastStates).toHaveLength(
    0,
  );
  expect(useDashboardStateStore.getState().hasUnsavedChanges).toBe(true);
});

test('should render the "Redo" action as disabled', async () => {
  setup(editableState);
  expect(screen.getByTestId('redo-action').parentElement).toBeDisabled();
});

test('should have correct redo button structure', async () => {
  setup(editableState);

  const redo = screen.getByTestId('redo-action');
  const redoButton = redo.parentElement;

  expect(redoButton).toBeInTheDocument();
  expect(redo).toBeInTheDocument();
  expect(redoButton).toBeDisabled();
});

test('names the undo and redo buttons after their actions', () => {
  setup(editableState);
  expect(
    screen.getByRole('button', { name: 'Undo the action' }),
  ).toBeInTheDocument();
  expect(
    screen.getByRole('button', { name: 'Redo the action' }),
  ).toBeInTheDocument();
});

test('should enable undo button when past actions exist', async () => {
  setup(editableState);
  createLayoutHistory();

  expect(screen.getByTestId('undo-action').parentElement).toBeEnabled();
  expect(screen.getByTestId('redo-action').parentElement).toBeDisabled();
});

test('should enable redo button after undo creates future history', async () => {
  setup(editableState);
  createLayoutHistory();

  expect(screen.getByTestId('undo-action').parentElement).toBeEnabled();

  await userEvent.click(screen.getByTestId('undo-action'));

  // The undo moved the state into the future stack — redo is now available.
  expect(screen.getByTestId('redo-action').parentElement).toBeEnabled();
  expect(useDashboardLayoutStore.temporal.getState().futureStates).toHaveLength(
    1,
  );

  await userEvent.click(screen.getByTestId('redo-action'));
  expect(useDashboardLayoutStore.temporal.getState().futureStates).toHaveLength(
    0,
  );
});

test('should enable undo button when real actions create past history', async () => {
  setup(editableState);

  expect(screen.getByTestId('undo-action').parentElement).toBeDisabled();

  createLayoutHistory();

  expect(screen.getByTestId('undo-action').parentElement).toBeEnabled();
});

test('should disable both buttons when no actions available', async () => {
  setup(editableState);

  expect(screen.getByTestId('undo-action').parentElement).toBeDisabled();
  expect(screen.getByTestId('redo-action').parentElement).toBeDisabled();
});

test('should render an enabled "Exit edit mode" button when there are no unsaved changes', async () => {
  setup(editableState);
  expect(screen.getByRole('button', { name: /exit edit mode/i })).toBeEnabled();
  expect(
    screen.queryByRole('button', { name: /discard/i }),
  ).not.toBeInTheDocument();
});

test('should render an enabled "Discard" button when there are unsaved changes', async () => {
  const unsavedState = {
    ...editableState,
    dashboardState: {
      ...editableState.dashboardState,
      hasUnsavedChanges: true,
    },
  };
  setup(unsavedState);
  expect(screen.getByRole('button', { name: /discard/i })).toBeEnabled();
  expect(
    screen.queryByRole('button', { name: /exit edit mode/i }),
  ).not.toBeInTheDocument();
});

test('should render the "Save" button as disabled', async () => {
  setup(editableState);
  expect(screen.getByText('Save').parentElement).toBeDisabled();
});

test('should save', async () => {
  mockSaveDashboardMutate.mockClear();
  const unsavedState = {
    ...editableState,
    dashboardState: {
      ...editableState.dashboardState,
      hasUnsavedChanges: true,
    },
  };
  setup(unsavedState);
  const save = screen.getByText('Save');
  expect(mockSaveDashboardMutate).not.toHaveBeenCalled();
  await userEvent.click(save);
  expect(mockSaveDashboardMutate).toHaveBeenCalledTimes(1);
});

test.each([
  [true, [{ id: 7, type: 1, label: 'viewer' }]],
  [false, undefined],
])(
  'overwrite includes viewers only when ENABLE_VIEWERS is %s',
  async (enabled, expected) => {
    window.featureFlags = { ENABLE_VIEWERS: enabled };
    const viewers = [{ id: 7, type: 1, label: 'viewer' }];
    setup({
      ...editableState,
      dashboardInfo: { ...editableState.dashboardInfo, viewers },
      dashboardState: {
        ...editableState.dashboardState,
        hasUnsavedChanges: true,
      },
    });
    await userEvent.click(screen.getByText('Save'));
    const [[{ data }]] = mockSaveDashboardMutate.mock.calls;
    if (expected) {
      expect(data.viewers).toEqual(expected);
    } else {
      expect(data).not.toHaveProperty('viewers');
    }
    window.featureFlags = {};
  },
);

test('should block saving and surface the size, limit, and config key when the layout exceeds the limit', async () => {
  const oversizedState = {
    ...editableState,
    dashboardState: {
      ...editableState.dashboardState,
      hasUnsavedChanges: true,
    },
    dashboardInfo: {
      ...editableState.dashboardInfo,
      common: {
        conf: {
          ...editableState.dashboardInfo.common.conf,
          // any non-empty layout serializes to more than 1 character
          SUPERSET_DASHBOARD_POSITION_DATA_LIMIT: 1,
        },
      },
    },
  };
  setup(oversizedState);
  await userEvent.click(screen.getByText('Save'));
  expect(onSave).not.toHaveBeenCalled();
  expect(addDangerToast).toHaveBeenCalledTimes(1);
  const [[message]] = addDangerToast.mock.calls;
  expect(message).toContain('too large to save');
  expect(message).toContain('the limit is 1');
  expect(message).toContain('SUPERSET_DASHBOARD_POSITION_DATA_LIMIT');
});

test('should NOT render the "Draft" status', async () => {
  const publishedState = {
    ...initialState,
    dashboardState: {
      ...initialState.dashboardState,
      isPublished: true,
    },
  };
  setup(publishedState);
  expect(screen.queryByText('Draft')).not.toBeInTheDocument();
});

test('should render the unselected fave icon', async () => {
  setup();
  expect(mockUseFavoriteStatus).toHaveBeenCalled();
  expect(screen.getByRole('img', { name: 'unstarred' })).toBeInTheDocument();
});

test('should render the selected fave icon', async () => {
  const favedState = {
    dashboardState: {
      ...initialState.dashboardState,
      isStarred: true,
    },
  };
  setup(favedState);
  expect(screen.getByRole('img', { name: 'starred' })).toBeInTheDocument();
});

test('should NOT render the fave icon on anonymous user', async () => {
  const anonymousUserState = {
    user: undefined,
  };
  setup(anonymousUserState);
  expect(() => screen.getByRole('img', { name: 'unstarred' })).toThrow(
    'Unable to find',
  );
  expect(() => screen.getByRole('img', { name: 'starred' })).toThrow(
    'Unable to find',
  );
});

test('should fave', async () => {
  setup();
  const fave = screen.getByRole('img', { name: 'unstarred' });
  expect(mockToggleFavorite).not.toHaveBeenCalled();
  await userEvent.click(fave);
  expect(mockToggleFavorite).toHaveBeenCalledTimes(1);
});

// FaveStar.onClick passes the *prior* isStarred value through; the toggle
// mutation flips it. So favoriting (unstarred → starred) sends `false`, and
// unfavoriting (starred → unstarred) sends `true`.
test('should toggle favorite with false when favoriting from the header', async () => {
  setup();
  const header = screen.getByTestId('dashboard-header-container');

  await userEvent.click(within(header).getByRole('img', { name: 'unstarred' }));
  expect(mockToggleFavorite).toHaveBeenCalledTimes(1);
  expect(mockToggleFavorite).toHaveBeenCalledWith(false);
});

test('should toggle favorite with true when unfavoriting from the header', async () => {
  setup({
    dashboardState: { ...initialState.dashboardState, isStarred: true },
  });
  const header = screen.getByTestId('dashboard-header-container');

  await userEvent.click(within(header).getByRole('img', { name: 'starred' }));
  expect(mockToggleFavorite).toHaveBeenCalledTimes(1);
  expect(mockToggleFavorite).toHaveBeenCalledWith(true);
});

test('should toggle the edit mode', async () => {
  const canEditState = {
    dashboardInfo: {
      ...initialState.dashboardInfo,
      dash_edit_perm: true,
    },
  };
  setup(canEditState);
  const editDashboard = screen.getByText('Edit dashboard');
  expect(screen.queryByText('Edit dashboard')).toBeInTheDocument();
  await userEvent.click(editDashboard);
  expect(logEvent).toHaveBeenCalled();
});

test('should NOT render the Edit dashboard button when embedded', async () => {
  // Embedded (Embedded SDK) dashboards authenticate with a guest token and so
  // have no userId. The Edit button must be hidden even with edit permission,
  // since the embedded context cannot handle entering/exiting edit mode.
  const embeddedCanEditState = {
    dashboardInfo: {
      ...initialState.dashboardInfo,
      dash_edit_perm: true,
      userId: undefined,
    },
  };
  setup(embeddedCanEditState);
  expect(screen.queryByTestId('edit-dashboard-button')).not.toBeInTheDocument();
});

test('should render the dropdown icon', async () => {
  setup();
  expect(screen.getByRole('img', { name: 'ellipsis' })).toBeInTheDocument();
});

test('should refresh the charts', async () => {
  setup({
    dashboardState: {
      ...initialState.dashboardState,
      sliceIds: [1],
    },
    charts: {
      1: { latestQueryFormData: { metric: 'value' } },
    },
  });
  await openActionsDropdown();
  await userEvent.click(screen.getByText('Refresh dashboard'));
  expect(onRefresh).toHaveBeenCalledTimes(1);
});

test('"Refresh dashboard" and "Set auto-refresh" are disabled while charts are loading', async () => {
  setup({
    dashboardState: {
      ...initialState.dashboardState,
      sliceIds: [1],
    },
    charts: {
      1: { chartUpdateStartTime: 2, chartUpdateEndTime: 1 },
    },
  });
  await openActionsDropdown();
  const refreshItem = screen
    .getByText('Refresh dashboard')
    .closest('[role="menuitem"]');
  const autoRefreshItem = screen
    .getByText('Set auto-refresh')
    .closest('[role="menuitem"]');
  expect(refreshItem).toHaveAttribute('aria-disabled', 'true');
  expect(autoRefreshItem).toHaveAttribute('aria-disabled', 'true');
  await userEvent.click(screen.getByText('Refresh dashboard'));
  expect(onRefresh).not.toHaveBeenCalled();
});

test('"Refresh dashboard" and "Set auto-refresh" become enabled once a loading chart finishes', async () => {
  // Mount with a chart still loading, then transition the same rendered tree
  // to finished via the real chart-update-succeeded action, so the test
  // catches a menu that stays disabled after the loading->finished switch
  // (a fresh "already finished" mount would not exercise that transition).
  const loadingState = {
    ...initialState,
    dashboardState: {
      ...initialState.dashboardState,
      sliceIds: [1],
    },
    charts: {
      1: { chartUpdateStartTime: 2, chartUpdateEndTime: 1 },
    },
  };
  seedHeaderStores(loadingState);
  const testStore = createStore(loadingState, reducerIndex);

  render(
    <div className="dashboard">
      <Header />
    </div>,
    {
      useRedux: true,
      useTheme: true,
      store: testStore,
    },
  );

  await openActionsDropdown();
  expect(
    screen.getByText('Refresh dashboard').closest('[role="menuitem"]'),
  ).toHaveAttribute('aria-disabled', 'true');

  testStore.dispatch(chartUpdateSucceeded([], 1));

  await waitFor(() => {
    expect(
      screen.getByText('Refresh dashboard').closest('[role="menuitem"]'),
    ).not.toHaveAttribute('aria-disabled', 'true');
  });
  expect(
    screen.getByText('Set auto-refresh').closest('[role="menuitem"]'),
  ).not.toHaveAttribute('aria-disabled', 'true');
});

test('shows Excel export progress after the header menu closes', async () => {
  const post = jest
    .spyOn(SupersetClient, 'post')
    .mockReturnValue(new Promise(() => {}) as never);
  setup({
    dashboardInfo: {
      ...initialState.dashboardInfo,
      dash_export_perm: true,
    },
  });

  await openActionsDropdown();
  await userEvent.hover(screen.getByText('Download'));
  await userEvent.click(await screen.findByText('Export Data to Excel'));

  await waitFor(() => {
    expect(addInfoToast).toHaveBeenCalledWith(
      'Preparing dashboard Excel export…',
      { duration: -1 },
    );
  });
  expect(screen.getByTestId('header-actions-menu')).not.toBeVisible();
  post.mockRestore();
});

test('auto-refresh uses onRefresh with filters and toggles refresh state', async () => {
  jest.useFakeTimers({ advanceTimers: true });
  onRefresh.mockResolvedValue(undefined);

  const originalRequestAnimationFrame = window.requestAnimationFrame;
  window.requestAnimationFrame = callback => {
    callback(0);
    return 0;
  };

  try {
    setup({
      dashboardState: {
        ...initialState.dashboardState,
        refreshFrequency: 10,
        sliceIds: [1, 2],
      },
      charts: {
        1: { latestQueryFormData: { metric: 'a' }, chartStatus: 'success' },
        2: { latestQueryFormData: { metric: 'b' }, chartStatus: 'success' },
      },
    });

    jest.advanceTimersByTime(10000);
    await waitFor(() =>
      expect(onRefresh).toHaveBeenCalledWith(
        [1, 2],
        true,
        2000,
        1,
        false,
        false,
        expect.any(Function),
      ),
    );

    expect(fetchCharts).not.toHaveBeenCalled();
    expect(startAutoRefresh).toHaveBeenCalled();
    expect(setStatus).toHaveBeenCalledWith(AutoRefreshStatus.Fetching);
    expect(setRefreshInFlight).toHaveBeenCalledWith(true);
    expect(setRefreshInFlight).toHaveBeenCalledWith(false);
    expect(endAutoRefresh).toHaveBeenCalled();
  } finally {
    window.requestAnimationFrame = originalRequestAnimationFrame;
    jest.useRealTimers();
  }
});

test('resume clears tab pause flag', async () => {
  useRealTimeDashboardMock.mockReturnValue({
    isRealTimeDashboard: true,
    isPaused: true,
    isPausedByTab: true,
    effectiveStatus: AutoRefreshStatus.Paused,
    lastSuccessfulRefresh: null,
    lastAutoRefreshTime: null,
    refreshErrorCount: 0,
    refreshFrequency: 10,
    setStatus,
    setPaused,
    setPausedByTab,
    recordSuccess,
    recordError,
    setFetchStartTime,
    autoRefreshPauseOnInactiveTab: true,
    setPauseOnInactiveTab: jest.fn(),
  });

  setup({
    dashboardState: {
      ...initialState.dashboardState,
      refreshFrequency: 10,
    },
  });

  await userEvent.click(screen.getByTestId('auto-refresh-toggle'));

  expect(setPaused).toHaveBeenCalledWith(false);
  expect(setPausedByTab).toHaveBeenCalledWith(false);
});

test('should render an extension component if one is supplied', async () => {
  const extensionsRegistry = getExtensionsRegistry();
  extensionsRegistry.set('dashboard.nav.right', () => (
    <>dashboard.nav.right extension component</>
  ));
  setupCodeOverrides();

  setup();
  expect(
    screen.getByText('dashboard.nav.right extension component'),
  ).toBeInTheDocument();
});

test('should NOT render MetadataBar when in edit mode', async () => {
  const state = {
    ...editableState,
    dashboardInfo: {
      ...initialState.dashboardInfo,
      userId: '123',
    },
  };
  setup(state);
  expect(
    screen.queryByText(state.dashboardInfo.changed_on_delta_humanized),
  ).not.toBeInTheDocument();
});

test('should NOT render MetadataBar when embedded', async () => {
  const state = {
    dashboardInfo: {
      ...initialState.dashboardInfo,
      userId: undefined,
    },
  };
  setup(state);
  expect(
    screen.queryByText(state.dashboardInfo.changed_on_delta_humanized),
  ).not.toBeInTheDocument();
});

test('should hide edit button and navbar, and show Exit fullscreen when in fullscreen mode', async () => {
  const fullscreenState = {
    ...initialState,
    dashboardState: {
      ...initialState.dashboardState,
      isFullscreenMode: true,
    },
  };

  setup(fullscreenState);
  expect(screen.queryByTestId('edit-dashboard-button')).not.toBeInTheDocument();
  expect(screen.getByTestId('actions-trigger')).toBeInTheDocument();
  expect(screen.queryByTestId('main-navigation')).not.toBeInTheDocument();
});

test('should show Exit fullscreen when in standalone mode at top level', async () => {
  // Default setup URL carries standalone=1. A user who clicked "Enter fullscreen"
  // must be able to get back out, so this must not be hidden outside an iframe.
  setup();
  await openActionsDropdown();
  expect(screen.getByText('Exit fullscreen')).toBeInTheDocument();
  expect(screen.queryByText('Enter fullscreen')).not.toBeInTheDocument();
});

test('should show Enter fullscreen when not in standalone mode', async () => {
  // Keep the router location and window.location in agreement. The shared mock
  // reports `?standalone=1`; leaving it would let this test pass on a stale
  // premise if the component ever read `location.search` instead of
  // `window.location.search`.
  const { useLocation } = jest.requireMock('react-router-dom');
  useLocation.mockReturnValue({
    pathname: '/dashboard',
    search: '',
    hash: '',
    state: undefined,
  });
  window.history.pushState({}, 'Test page', '/dashboard');
  setup();
  await openActionsDropdown();
  expect(screen.getByText('Enter fullscreen')).toBeInTheDocument();
  expect(screen.queryByText('Exit fullscreen')).not.toBeInTheDocument();
});

test('should hide the fullscreen toggle entirely inside an iframe', async () => {
  // Exiting inside an iframe reloads without the standalone param and restores the
  // full Superset nav, breaking the embed — so neither direction is offered.
  mockIsInIframe.mockReturnValue(true);
  setup();
  await openActionsDropdown();
  expect(screen.queryByText('Exit fullscreen')).not.toBeInTheDocument();
  expect(screen.queryByText('Enter fullscreen')).not.toBeInTheDocument();
});

test('should render MetadataBar when not in edit mode and not embedded', async () => {
  const state = {
    dashboardInfo: {
      ...initialState.dashboardInfo,
      userId: '123',
    },
  };
  setup(state);
  expect(
    screen.getByText(state.dashboardInfo.changed_on_delta_humanized),
  ).toBeInTheDocument();
});

test('should show UnsavedChangesModal when there are unsaved changes and user tries to navigate', async () => {
  (useUnsavedChangesPrompt as jest.Mock).mockReturnValue({
    showModal: true,
    setShowModal: jest.fn(),
    handleConfirmNavigation: jest.fn(),
    handleSaveAndCloseModal: jest.fn(),
  });

  setup({ ...editableState });

  const modalTitle: HTMLElement = await screen.findByText(
    'Save changes to your dashboard?',
  );

  const modalBody: HTMLElement = await screen.findByText(
    "If you don't save, changes will be lost.",
  );

  expect(modalTitle).toBeInTheDocument();
  expect(modalBody).toBeInTheDocument();
});

test('should call handleSaveAndCloseModal when Save is clicked in UnsavedChangesModal', async () => {
  const handleSaveAndCloseModal = jest.fn();

  (useUnsavedChangesPrompt as jest.Mock).mockReturnValue({
    showModal: true,
    setShowModal: jest.fn(),
    handleConfirmNavigation: jest.fn(),
    handleSaveAndCloseModal,
  });

  setup({ ...editableState });

  const modal: HTMLElement = await screen.findByRole('dialog');
  const saveButton: HTMLElement = within(modal).getByRole('button', {
    name: /save/i,
  });

  await userEvent.click(saveButton);

  expect(handleSaveAndCloseModal).toHaveBeenCalled();
});

test('should call handleConfirmNavigation when user confirms navigation in UnsavedChangesModal', async () => {
  const handleConfirmNavigation = jest.fn();

  (useUnsavedChangesPrompt as jest.Mock).mockReturnValue({
    showModal: true,
    setShowModal: jest.fn(),
    handleConfirmNavigation,
    handleSaveAndCloseModal: jest.fn(),
  });

  setup({ ...editableState });

  const modal: HTMLElement = await screen.findByRole('dialog');
  const discardButton: HTMLElement = within(modal).getByRole('button', {
    name: /discard/i,
  });

  await userEvent.click(discardButton);

  expect(handleConfirmNavigation).toHaveBeenCalled();
});

test('should call setShowUnsavedChangesModal(false) on cancel', async () => {
  const setShowModal = jest.fn();

  (useUnsavedChangesPrompt as jest.Mock).mockReturnValue({
    showModal: true,
    setShowModal,
    handleConfirmNavigation: jest.fn(),
    handleSaveAndCloseModal: jest.fn(),
  });

  setup({ ...editableState });

  const modal: HTMLElement = await screen.findByRole('dialog');
  const closeButton: HTMLElement = within(modal).getByRole('button', {
    name: /close/i,
  });

  await userEvent.click(closeButton);

  expect(setShowModal).toHaveBeenCalledWith(false);
});

test('should clear history and unsaved changes when entering edit mode', async () => {
  const canEditState = {
    dashboardInfo: {
      ...initialState.dashboardInfo,
      dash_edit_perm: true,
    },
  };

  setup(canEditState);
  useDashboardStateStore.setState({ hasUnsavedChanges: true });

  // Seed zundo history so we can prove entering edit mode clears it.
  createLayoutHistory();
  expect(
    useDashboardLayoutStore.temporal.getState().pastStates.length,
  ).toBeGreaterThan(0);

  const editButton = screen.getByText('Edit dashboard');
  await userEvent.click(editButton);

  expect(useDashboardLayoutStore.temporal.getState().pastStates).toHaveLength(
    0,
  );
  expect(useDashboardStateStore.getState().hasUnsavedChanges).toBe(false);
});

test('should mark theme change as unsaved when in edit mode', async () => {
  useDashboardStateStore.setState({ editMode: true });
  const dashboardInfo = {
    ...editableState.dashboardInfo,
    theme: 'LIGHT',
  };
  const testStore = createStore(
    {
      ...initialState,
      ...editableState,
      dashboardInfo,
    },
    reducerIndex,
  );
  useDashboardInfoStore.setState({
    dashboardInfo: dashboardInfo as unknown as DashboardInfo,
  });
  useDashboardStateStore.setState({ hasUnsavedChanges: false });

  render(
    <div className="dashboard">
      <Header />
    </div>,
    {
      useRedux: true,
      useTheme: true,
      store: testStore,
    },
  );

  expect(useDashboardStateStore.getState().hasUnsavedChanges).toBe(false);

  act(() => {
    useDashboardInfoStore.setState({
      dashboardInfo: {
        ...dashboardInfo,
        theme: 'DARK',
      } as unknown as DashboardInfo,
    });
  });

  await waitFor(() => {
    expect(useDashboardStateStore.getState().hasUnsavedChanges).toBe(true);
  });
});

test('should not mark initial theme as unsaved change', async () => {
  useDashboardStateStore.setState({ hasUnsavedChanges: false });
  setup({
    ...editableState,
    dashboardInfo: {
      ...editableState.dashboardInfo,
      theme: 'LIGHT',
    },
  });

  expect(useDashboardStateStore.getState().hasUnsavedChanges).toBe(false);
});

test('should sync theme ref when navigating between dashboards', async () => {
  const dashboardInfo = {
    ...initialState.dashboardInfo,
    theme: 'LIGHT',
  };
  const testStore = createStore(
    {
      ...initialState,
      dashboardInfo,
    },
    reducerIndex,
  );
  useDashboardInfoStore.setState({
    dashboardInfo: dashboardInfo as unknown as DashboardInfo,
  });
  useDashboardStateStore.setState({ hasUnsavedChanges: false });

  render(
    <div className="dashboard">
      <Header />
    </div>,
    {
      useRedux: true,
      useTheme: true,
      store: testStore,
    },
  );

  // Navigating to another dashboard updates the dashboardInfo Zustand store
  // (the real mechanism post-migration), which should sync the theme ref
  // without marking unsaved changes.
  useDashboardInfoStore.setState({
    dashboardInfo: {
      ...dashboardInfo,
      id: 2,
      theme: 'DARK',
    } as unknown as DashboardInfo,
  });

  await waitFor(() => {
    expect(useDashboardStateStore.getState().hasUnsavedChanges).toBe(false);
  });
});

test('should not duplicate subdirectory prefix when toggling fullscreen', async () => {
  const { useLocation } = jest.requireMock('react-router-dom');
  // Simulate React Router with basename=/pcs: useLocation returns path relative to basename
  useLocation.mockReturnValue({
    pathname: '/dashboard',
    search: '?standalone=1',
    hash: '',
    state: undefined,
  });
  // Simulate browser URL including the subdirectory prefix
  window.history.pushState({}, 'Test page', '/pcs/dashboard?standalone=1');

  setup();
  await openActionsDropdown();
  await userEvent.click(screen.getByText('Exit fullscreen'));

  // history.replace must be called with the Router-relative path, not window.location.pathname.
  // If the subdirectory prefix (/pcs) were included, React Router would prepend it again,
  // producing /pcs/pcs/dashboard (the bug). The path must start with /dashboard, not /pcs/.
  expect(mockHistoryReplace).toHaveBeenCalledWith(
    expect.not.stringMatching(/^\/pcs\//),
  );
  expect(mockHistoryReplace).toHaveBeenCalledWith(
    expect.stringMatching(/^\/dashboard(\?|$)/),
  );
});

test('should not duplicate subdirectory prefix when entering fullscreen', async () => {
  const { useLocation } = jest.requireMock('react-router-dom');
  useLocation.mockReturnValue({
    pathname: '/dashboard',
    search: '',
    hash: '',
    state: undefined,
  });
  window.history.pushState({}, 'Test page', '/pcs/dashboard');

  setup();
  await openActionsDropdown();
  await userEvent.click(screen.getByText('Enter fullscreen'));

  expect(mockHistoryReplace).toHaveBeenCalledWith(
    expect.not.stringMatching(/^\/pcs\//),
  );
  expect(mockHistoryReplace).toHaveBeenCalledWith(
    expect.stringMatching(/^\/dashboard\?standalone=1$/),
  );
});

test('share URL should use browser-absolute pathname to preserve subdirectory prefix', async () => {
  const { useLocation } = jest.requireMock('react-router-dom');
  // Router returns path without the subdirectory prefix
  useLocation.mockReturnValue({
    pathname: '/dashboard',
    search: '',
    hash: '',
    state: undefined,
  });
  // Browser URL includes the full prefix
  window.history.pushState({}, 'Test page', '/pcs/dashboard');

  const { container } = setup();
  // The share/embed URL must use window.location.pathname so that shared links
  // include the subdirectory prefix and work outside the React Router context.
  const emailLink = container.querySelector('[data-test="share-by-email"]');
  if (emailLink) {
    expect(emailLink.getAttribute('href')).toMatch(/\/pcs\/dashboard/);
  }
});

const headerActionsMenuVisibilityCases = [
  {
    name: 'view mode with no edit or save permission',
    stateOverrides: {},
    visible: ['Refresh dashboard', 'Set auto-refresh'],
    hidden: ['Edit properties', 'Save as', 'View version history'],
  },
  {
    name: 'view mode with save permission',
    stateOverrides: {
      dashboardInfo: { ...initialState.dashboardInfo, dash_save_perm: true },
    },
    visible: ['Refresh dashboard', 'Set auto-refresh', 'Save as'],
    hidden: ['Edit properties', 'View version history'],
  },
  {
    name: 'view mode with edit permission and version history enabled',
    stateOverrides: {
      dashboardInfo: { ...initialState.dashboardInfo, dash_edit_perm: true },
    },
    featureFlags: { VERSION_HISTORY: true },
    visible: ['Refresh dashboard', 'Set auto-refresh', 'View version history'],
    hidden: ['Edit properties', 'Save as'],
  },
  {
    name: 'view mode with edit and save permission and version history enabled',
    stateOverrides: {
      dashboardInfo: {
        ...initialState.dashboardInfo,
        dash_edit_perm: true,
        dash_save_perm: true,
      },
    },
    featureFlags: { VERSION_HISTORY: true },
    visible: ['Save as', 'View version history'],
    hidden: ['Edit properties'],
  },
  {
    name: 'view mode with the canvas flag on and canvas write permission',
    stateOverrides: {
      user: {
        ...initialState.user,
        roles: { Admin: [['can_write', 'Canvas']] },
      },
    },
    featureFlags: { CANVAS: true },
    visible: ['Create canvas from dashboard'],
    hidden: ['Edit properties'],
  },
  {
    name: 'view mode with the canvas flag on but no canvas write permission',
    stateOverrides: {},
    featureFlags: { CANVAS: true },
    visible: ['Refresh dashboard'],
    hidden: ['Create canvas from dashboard'],
  },
  {
    name: 'view mode with canvas write permission but the flag off',
    stateOverrides: {
      user: {
        ...initialState.user,
        roles: { Admin: [['can_write', 'Canvas']] },
      },
    },
    visible: ['Refresh dashboard'],
    hidden: ['Create canvas from dashboard'],
  },
  {
    name: 'edit mode with edit and save permission',
    stateOverrides: {
      dashboardState: { ...initialState.dashboardState, editMode: true },
      dashboardInfo: {
        ...initialState.dashboardInfo,
        dash_edit_perm: true,
        dash_save_perm: true,
      },
      user: {
        ...initialState.user,
        roles: { Admin: [['can_write', 'Canvas']] },
      },
    },
    // The canvas flag and permission are on, so only edit mode hides the
    // convert item.
    featureFlags: { VERSION_HISTORY: true, CANVAS: true },
    // Edit properties and Save as are authoring actions available in edit
    // mode; Refresh dashboard, auto-refresh, and version history are
    // consumption-only actions hidden while editing.
    visible: ['Edit properties', 'Save as'],
    hidden: [
      'Refresh dashboard',
      'Set auto-refresh',
      'View version history',
      'Create canvas from dashboard',
    ],
  },
];

test.each(headerActionsMenuVisibilityCases)(
  'header actions menu shows the right items: $name',
  async ({ stateOverrides, featureFlags, visible, hidden }) => {
    window.featureFlags = featureFlags ?? {};
    setup(stateOverrides);
    await openActionsDropdown();
    visible.forEach(label => {
      expect(screen.getByText(label)).toBeInTheDocument();
    });
    hidden.forEach(label => {
      expect(screen.queryByText(label)).not.toBeInTheDocument();
    });
    window.featureFlags = {};
  },
);

// The browser-side PDF / image export captures the `.dashboard` element. In
// edit mode that element also contains the builder side pane, so the export
// would include editing chrome. The client-side exports must therefore be
// unavailable while editing.
const openDownloadSubmenu = async () => {
  await openActionsDropdown();
  await userEvent.hover(screen.getByText('Download'));
  await screen.findByText('Export to PDF');
};

// Without `can_csv` the export items are disabled for permission reasons,
// which would mask the edit-mode behavior under test.
const canExportState = {
  user: { ...initialState.user, roles: { Admin: [['can_csv', 'Superset']] } },
};

const menuItemFor = (label: string) =>
  screen.getByText(label).closest('[role="menuitem"]') as HTMLElement;

test('client-side PDF and image exports are enabled outside edit mode', async () => {
  window.featureFlags = {};
  setup(canExportState);
  await openDownloadSubmenu();
  expect(menuItemFor('Export to PDF')).not.toHaveAttribute(
    'aria-disabled',
    'true',
  );
  expect(menuItemFor('Download as Image')).not.toHaveAttribute(
    'aria-disabled',
    'true',
  );
});

test('client-side PDF and image exports are unavailable in edit mode', async () => {
  window.featureFlags = {};
  setup({ ...editableState, ...canExportState });
  await openDownloadSubmenu();
  expect(menuItemFor('Export to PDF')).toHaveAttribute('aria-disabled', 'true');
  expect(menuItemFor('Download as Image')).toHaveAttribute(
    'aria-disabled',
    'true',
  );
});

test('shows the localized title while it still names the current title', () => {
  setup({
    dashboardState: {
      ...initialState.dashboardState,
      localizedTitle: 'Tableau de bord',
      localizedTitleFor: 'Dashboard Title',
    },
  });

  expect(screen.getAllByText('Tableau de bord').length).toBeGreaterThan(0);
  expect(
    screen.getByRole('heading', { level: 1, name: 'Tableau de bord' }),
  ).toBeInTheDocument();
  expect(screen.queryByText('Dashboard Title')).not.toBeInTheDocument();
});

test('falls back to the canonical title once a rename outdates the translation', () => {
  // localizedTitleFor records the title the translation was resolved for, so a
  // rename leaves it stale and the canonical title has to win until a reload
  // supplies a fresh one.
  setup({
    dashboardState: {
      ...initialState.dashboardState,
      localizedTitle: 'Tableau de bord',
      localizedTitleFor: 'A Previous Title',
    },
  });

  expect(
    screen.getByRole('heading', { level: 1, name: 'Dashboard Title' }),
  ).toBeInTheDocument();
  expect(screen.queryByText('Tableau de bord')).not.toBeInTheDocument();
});

test('edits target the canonical title, not the localized one', () => {
  setup({
    ...editableState,
    dashboardState: {
      ...editableState.dashboardState,
      localizedTitle: 'Tableau de bord',
      localizedTitleFor: 'Dashboard Title',
    },
  });

  expect(screen.getByDisplayValue('Dashboard Title')).toBeInTheDocument();
  expect(screen.queryByDisplayValue('Tableau de bord')).not.toBeInTheDocument();
});

const cachedChartState = {
  charts: {
    1: {
      chartStatus: 'rendered',
      queriesResponse: [
        {
          is_cached: true,
          cached_dttm: new Date().toISOString().split('.')[0],
          cache_timeout: 300,
        },
      ],
    },
  },
  dashboardState: { ...initialState.dashboardState, sliceIds: [1] },
  dashboardInfo: {
    ...initialState.dashboardInfo,
    metadata: { show_chart_timestamps: true },
  },
};

test('shows cached data age when chart query timestamps are on', () => {
  setup(cachedChartState);
  expect(screen.getByTestId('cache-freshness-indicator')).toBeInTheDocument();
});

test('hides cached data age when chart query timestamps are off', () => {
  setup({
    ...cachedChartState,
    dashboardInfo: { ...initialState.dashboardInfo, metadata: {} },
  });
  expect(
    screen.queryByTestId('cache-freshness-indicator'),
  ).not.toBeInTheDocument();
});

test('hides cached data age when no chart is cached', () => {
  setup({
    ...cachedChartState,
    charts: {
      1: {
        chartStatus: 'rendered',
        queriesResponse: [
          { is_cached: false, cached_dttm: null, cache_timeout: 300 },
        ],
      },
    },
    dashboardState: { ...initialState.dashboardState, sliceIds: [1] },
  });
  expect(
    screen.queryByTestId('cache-freshness-indicator'),
  ).not.toBeInTheDocument();
});

test('hides cached data age in edit mode', () => {
  setup({
    ...cachedChartState,
    dashboardState: { ...cachedChartState.dashboardState, editMode: true },
  });
  expect(
    screen.queryByTestId('cache-freshness-indicator'),
  ).not.toBeInTheDocument();
});

test('hides cached data age when embedded', () => {
  setup({
    ...cachedChartState,
    dashboardInfo: { ...cachedChartState.dashboardInfo, userId: undefined },
  });
  expect(
    screen.queryByTestId('cache-freshness-indicator'),
  ).not.toBeInTheDocument();
});

test('hides cached data age on mobile', () => {
  const restoreMatchMedia = mockMobileMatchMedia();
  const restoreFlags = enableMobileConsumptionFlag();
  try {
    setup(cachedChartState);
    expect(
      screen.queryByTestId('cache-freshness-indicator'),
    ).not.toBeInTheDocument();
  } finally {
    restoreFlags();
    restoreMatchMedia();
  }
});
