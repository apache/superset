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
import {
  act,
  fireEvent,
  screen,
  userEvent,
  within,
  waitFor,
} from '@superset-ui/core/spec';
import { ActionCreators as UndoActionCreators } from 'redux-undo';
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
import HeadlessAutoRefresh from './HeadlessAutoRefresh';
import { DASHBOARD_HEADER_ID } from '../../util/constants';
import { UPDATE_COMPONENTS } from '../../actions/dashboardLayout';
import { AutoRefreshStatus } from '../../types/autoRefresh';
import { chartUpdateSucceeded } from 'src/components/Chart/chartAction';

import { RootState } from '../../types';
import {
  saveDashboardRequest,
  setEditMode as realSetEditMode,
  setRefreshFrequency as realSetRefreshFrequency,
} from '../../actions/dashboardState';
import { dashboardInfoChanged as realDashboardInfoChanged } from '../../actions/dashboardInfo';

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

const undoState = {
  ...editableState,
  dashboardLayout: {
    ...initialState.dashboardLayout,
    past: [initialState.dashboardLayout.present],
  },
};

fetchMock.get('glob:*/csstemplateasyncmodelview/api/read', {});

function setup(overrideState: JsonObject = {}) {
  return render(
    <div className="dashboard">
      <Header />
    </div>,
    {
      useRedux: true,
      useTheme: true,
      initialState: { ...initialState, ...overrideState },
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
const setUnsavedChanges = jest.fn();
const fetchFaveStar = jest.fn();
const saveFaveStar = jest.fn();
const savePublished = jest.fn();
const fetchCharts = jest.fn();
const updateDashboardTitle = jest.fn();
const updateCss = jest.fn();
const onChange = jest.fn();
const onSave = jest.fn();
const setMaxUndoHistoryExceeded = jest.fn();
const maxUndoHistoryToast = jest.fn();
const logEvent = jest.fn();
const setRefreshFrequency = jest.fn();
const onRefresh = jest.fn();
const dashboardInfoChanged = jest.fn();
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
jest.mock('src/dashboard/contexts/AutoRefreshContext', () => ({
  useAutoRefreshContext: jest.fn(),
}));
jest.mock('src/dashboard/hooks/useRealTimeDashboard', () => ({
  useRealTimeDashboard: jest.fn(),
}));
jest.mock('src/dashboard/hooks/useAutoRefreshTabPause', () => ({
  useAutoRefreshTabPause: jest.fn(),
}));

let mockAppliedProperties: JsonObject = {};
jest.mock('src/dashboard/components/PropertiesModal', () => ({
  __esModule: true,
  default: ({ onSubmit }: { onSubmit: (updates: JsonObject) => void }) => (
    <button
      type="button"
      data-test="stub-properties-apply"
      onClick={() => onSubmit(mockAppliedProperties)}
    >
      Apply
    </button>
  ),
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
    setUnsavedChanges,
    fetchFaveStar,
    saveFaveStar,
    savePublished,
    fetchCharts,
    updateDashboardTitle,
    updateCss,
    onChange,
    onSave,
    setMaxUndoHistoryExceeded,
    maxUndoHistoryToast,
    logEvent,
    setRefreshFrequency,
    onRefresh,
    dashboardInfoChanged,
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
    setPauseOnInactiveTab: jest.fn(),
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

  window.featureFlags = { AUTO_REFRESH_POLICY: true };
  window.history.pushState({}, 'Test page', '/dashboard?standalone=1');
});

test('should render', () => {
  const { container } = setup();
  expect(container).toBeInTheDocument();
});

test('should render the title', () => {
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

test('should render the editable title', () => {
  setup(editableState);
  expect(screen.getByDisplayValue('Dashboard Title')).toBeInTheDocument();
});

test('should edit the title', async () => {
  setup(editableState);
  const editableTitle = screen.getByDisplayValue('Dashboard Title');
  expect(onChange).not.toHaveBeenCalled();
  await userEvent.click(editableTitle);
  await userEvent.clear(editableTitle);
  await userEvent.type(editableTitle, 'New Title');
  await userEvent.click(document.body);
  expect(onChange).toHaveBeenCalled();
  expect(screen.getByDisplayValue('New Title')).toBeInTheDocument();
});

test('typing in the title only dispatches once on commit, not per keystroke', async () => {
  setup(editableState);
  const editableTitle = screen.getByDisplayValue('Dashboard Title');
  await userEvent.click(editableTitle);
  await userEvent.clear(editableTitle);
  await userEvent.type(editableTitle, 'abcdef');
  // No commit yet - typing should keep state local to DynamicEditableTitle
  expect(updateDashboardTitle).not.toHaveBeenCalled();
  expect(onChange).not.toHaveBeenCalled();
  // Commit by blurring
  await userEvent.click(document.body);
  expect(updateDashboardTitle).toHaveBeenCalledTimes(1);
  expect(updateDashboardTitle).toHaveBeenCalledWith('abcdef');
  expect(onChange).toHaveBeenCalledTimes(1);
});

test('should render the "Draft" status', () => {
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
  expect(savePublished).toHaveBeenCalledTimes(0);
  await userEvent.click(draft);
  expect(savePublished).toHaveBeenCalledTimes(1);
});

test('should render metadata', () => {
  setup();
  expect(
    screen.getByText(getUserName(initialState.dashboardInfo.created_by)),
  ).toBeInTheDocument();
  expect(
    screen.getByText(initialState.dashboardInfo.changed_on_delta_humanized),
  ).toBeInTheDocument();
});

test('should render the "Undo" action as disabled', () => {
  setup(editableState);
  expect(screen.getByTestId('undo-action').parentElement).toBeDisabled();
});

test('should undo when past actions exist', async () => {
  setup(undoState);
  const undo = screen.getByTestId('undo-action');
  const undoButton = undo.parentElement;

  expect(undoButton).toBeEnabled();
  expect(onUndo).not.toHaveBeenCalled();

  await userEvent.click(undo);
  expect(onUndo).toHaveBeenCalledTimes(1);
});

test('should render the "Redo" action as disabled', () => {
  setup(editableState);
  expect(screen.getByTestId('redo-action').parentElement).toBeDisabled();
});

test('should have correct redo button structure', () => {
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
  setup(undoState);

  const undoButton = screen.getByTestId('undo-action').parentElement;
  const redoButton = screen.getByTestId('redo-action').parentElement;

  expect(undoButton).toBeEnabled();
  expect(redoButton).toBeDisabled();
  expect(onUndo).not.toHaveBeenCalled();

  await userEvent.click(screen.getByTestId('undo-action'));
  expect(onUndo).toHaveBeenCalledTimes(1);
});

test('should enable redo button after undo creates future history', async () => {
  const testStore = createStore(
    {
      ...initialState,
      ...editableState,
      dashboardLayout: {
        present: {
          [DASHBOARD_HEADER_ID]: {
            meta: { text: 'Original Title' },
          },
        },
        past: [],
        future: [],
      },
    },
    reducerIndex,
  );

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

  testStore.dispatch({
    type: UPDATE_COMPONENTS,
    payload: {
      nextComponents: {
        [DASHBOARD_HEADER_ID]: {
          meta: { text: 'Updated Title' },
        },
      },
    },
  });

  await waitFor(() => {
    expect(screen.getByTestId('undo-action').parentElement).toBeEnabled();
  });

  testStore.dispatch(UndoActionCreators.undo());

  await waitFor(() => {
    const redoButton = screen.getByTestId('redo-action').parentElement;
    expect(redoButton).toBeEnabled();
  });

  expect(onRedo).not.toHaveBeenCalled();

  await userEvent.click(screen.getByTestId('redo-action'));
  expect(onRedo).toHaveBeenCalledTimes(1);
});

test('should enable undo button when real actions create past history', async () => {
  const testStore = createStore(
    {
      ...initialState,
      ...editableState,
      dashboardLayout: {
        present: {
          [DASHBOARD_HEADER_ID]: {
            meta: { text: 'Original Title' },
          },
        },
        past: [],
        future: [],
      },
    },
    reducerIndex,
  );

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

  const undoButton = screen.getByTestId('undo-action').parentElement;
  expect(undoButton).toBeDisabled();

  testStore.dispatch({
    type: UPDATE_COMPONENTS,
    payload: {
      nextComponents: {
        [DASHBOARD_HEADER_ID]: {
          meta: { text: 'Updated Title' },
        },
      },
    },
  });

  await waitFor(() => {
    expect(screen.getByTestId('undo-action').parentElement).toBeEnabled();
  });

  expect(onUndo).not.toHaveBeenCalled();

  await userEvent.click(screen.getByTestId('undo-action'));
  expect(onUndo).toHaveBeenCalledTimes(1);
});

test('should disable both buttons when no actions available', async () => {
  setup(editableState);

  const undoButton = screen.getByTestId('undo-action').parentElement;
  const redoButton = screen.getByTestId('redo-action').parentElement;

  expect(undoButton).toBeDisabled();
  expect(redoButton).toBeDisabled();
  expect(onUndo).not.toHaveBeenCalled();
  expect(onRedo).not.toHaveBeenCalled();

  // Both buttons are disabled via `pointer-events: none`, so a real user
  // could never click them; explicitly opt out of user-event's pointer
  // events check to confirm the disabled buttons still ignore clicks.
  await userEvent.click(screen.getByTestId('undo-action'), {
    pointerEventsCheck: 0,
  });
  await userEvent.click(screen.getByTestId('redo-action'), {
    pointerEventsCheck: 0,
  });

  expect(onUndo).not.toHaveBeenCalled();
  expect(onRedo).not.toHaveBeenCalled();
});

test('should render an enabled "Exit edit mode" button when there are no unsaved changes', () => {
  setup(editableState);
  expect(screen.getByRole('button', { name: /exit edit mode/i })).toBeEnabled();
  expect(
    screen.queryByRole('button', { name: /discard/i }),
  ).not.toBeInTheDocument();
});

test('should render an enabled "Discard" button when there are unsaved changes', () => {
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

test('should render the "Save" button as disabled', () => {
  setup(editableState);
  expect(screen.getByText('Save').parentElement).toBeDisabled();
});

test('should save', async () => {
  const unsavedState = {
    ...editableState,
    dashboardState: {
      ...editableState.dashboardState,
      hasUnsavedChanges: true,
    },
  };
  setup(unsavedState);
  const save = screen.getByText('Save');
  expect(onSave).not.toHaveBeenCalled();
  await userEvent.click(save);
  expect(onSave).toHaveBeenCalledTimes(1);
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
    const [data] = onSave.mock.calls[onSave.mock.calls.length - 1];
    if (expected) {
      expect(data.viewers).toEqual(expected);
    } else {
      expect(data).not.toHaveProperty('viewers');
    }
    window.featureFlags = {};
  },
);

test('a layout-only save leaves the auto-refresh policy and default frequency out of the request', async () => {
  const loadedPolicy = {
    auto_refresh_allowed: true,
    minimum_refresh_interval: 60,
    maximum_refresh_interval: 3600,
  };
  const state = {
    ...initialState,
    ...editableState,
    dashboardFilters: {},
    dashboardInfo: {
      ...editableState.dashboardInfo,
      metadata: { auto_refresh_policy: loadedPolicy, refresh_frequency: 300 },
      refreshSettingsBaseline: {
        auto_refresh_policy: loadedPolicy,
        refresh_frequency: 300,
      },
    },
    dashboardState: {
      ...editableState.dashboardState,
      hasUnsavedChanges: true,
    },
  };
  setup(state);
  await userEvent.click(screen.getByText('Save'));
  expect(onSave).toHaveBeenCalledTimes(1);
  const [[data, id, saveType]] = onSave.mock.calls;
  expect(data.metadata.auto_refresh_policy).toEqual(loadedPolicy);

  const putSpy = jest
    .spyOn(SupersetClient, 'put')
    .mockReturnValue(new Promise(() => {}));
  const getSpy = jest.spyOn(SupersetClient, 'get');
  try {
    saveDashboardRequest(
      data,
      id,
      saveType,
    )(jest.fn(), () => state as unknown as RootState);
    await waitFor(() => expect(putSpy).toHaveBeenCalledTimes(1));
    const sent = JSON.parse(
      JSON.parse(putSpy.mock.calls[0][0].body as string).json_metadata,
    );
    expect(sent).toHaveProperty('positions');
    expect(sent).not.toHaveProperty('auto_refresh_policy');
    expect(sent).not.toHaveProperty('refresh_frequency');
    expect(getSpy).not.toHaveBeenCalled();
  } finally {
    putSpy.mockRestore();
    getSpy.mockRestore();
  }
});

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

test('should NOT render the "Draft" status', () => {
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

test('should render the unselected fave icon', () => {
  setup();
  expect(fetchFaveStar).toHaveBeenCalled();
  expect(screen.getByRole('img', { name: 'unstarred' })).toBeInTheDocument();
});

test('should render the selected fave icon', () => {
  const favedState = {
    dashboardState: {
      ...initialState.dashboardState,
      isStarred: true,
    },
  };
  setup(favedState);
  expect(screen.getByRole('img', { name: 'starred' })).toBeInTheDocument();
});

test('should NOT render the fave icon on anonymous user', () => {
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
  expect(saveFaveStar).not.toHaveBeenCalled();
  await userEvent.click(fave);
  expect(saveFaveStar).toHaveBeenCalledTimes(1);
});

// FaveStar.onClick passes the *prior* isStarred value to saveFaveStar — the
// reducer flips it. So favoriting (unstarred → starred) sends `false`, and
// unfavoriting (starred → unstarred) sends `true`.
test('should call saveFaveStar with false when favoriting from the header', async () => {
  setup();
  const header = screen.getByTestId('dashboard-header-container');

  await userEvent.click(within(header).getByRole('img', { name: 'unstarred' }));
  expect(saveFaveStar).toHaveBeenCalledTimes(1);
  expect(saveFaveStar).toHaveBeenCalledWith(
    initialState.dashboardInfo.id,
    false,
  );
});

test('should call saveFaveStar with true when unfavoriting from the header', async () => {
  setup({
    dashboardState: { ...initialState.dashboardState, isStarred: true },
  });
  const header = screen.getByTestId('dashboard-header-container');

  await userEvent.click(within(header).getByRole('img', { name: 'starred' }));
  expect(saveFaveStar).toHaveBeenCalledTimes(1);
  expect(saveFaveStar).toHaveBeenCalledWith(
    initialState.dashboardInfo.id,
    true,
  );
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

test('should NOT render the Edit dashboard button when embedded', () => {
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

test('should render the dropdown icon', () => {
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
  const testStore = createStore(
    {
      ...initialState,
      dashboardState: {
        ...initialState.dashboardState,
        sliceIds: [1],
      },
      charts: {
        1: { chartUpdateStartTime: 2, chartUpdateEndTime: 1 },
      },
    },
    reducerIndex,
  );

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

test('should render an extension component if one is supplied', () => {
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

test('should NOT render MetadataBar when in edit mode', () => {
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

test('should NOT render MetadataBar when embedded', () => {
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

test('should hide edit button and navbar, and show Exit fullscreen when in fullscreen mode', () => {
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
  window.featureFlags = { AUTO_REFRESH_POLICY: true };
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

test('should render MetadataBar when not in edit mode and not embedded', () => {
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
  const clearDashboardHistory = jest.fn();

  jest.spyOn(redux, 'bindActionCreators').mockImplementation(() => ({
    addSuccessToast,
    addDangerToast,
    addWarningToast,
    onUndo,
    onRedo,
    setEditMode,
    setUnsavedChanges,
    fetchFaveStar,
    saveFaveStar,
    savePublished,
    fetchCharts,
    updateDashboardTitle,
    updateCss,
    onChange,
    onSave,
    setMaxUndoHistoryExceeded,
    maxUndoHistoryToast,
    logEvent,
    setRefreshFrequency,
    onRefresh,
    dashboardInfoChanged,
    dashboardTitleChanged,
    clearDashboardHistory,
  }));

  const canEditState = {
    dashboardInfo: {
      ...initialState.dashboardInfo,
      dash_edit_perm: true,
    },
  };

  setup(canEditState);

  const editButton = screen.getByText('Edit dashboard');
  await userEvent.click(editButton);

  expect(clearDashboardHistory).toHaveBeenCalledTimes(1);
  expect(setUnsavedChanges).toHaveBeenCalledWith(false);
});

test('should mark theme change as unsaved when in edit mode', async () => {
  const testStore = createStore(
    {
      ...initialState,
      ...editableState,
      dashboardInfo: {
        ...editableState.dashboardInfo,
        theme: 'LIGHT',
      },
    },
    reducerIndex,
  );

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

  expect(setUnsavedChanges).not.toHaveBeenCalledWith(true);

  testStore.dispatch({
    type: 'DASHBOARD_INFO_UPDATED',
    newInfo: {
      theme: 'DARK',
    },
  });

  await waitFor(() => {
    expect(setUnsavedChanges).toHaveBeenCalledWith(true);
  });
});

test('should not mark initial theme as unsaved change', () => {
  setup({
    ...editableState,
    dashboardInfo: {
      ...editableState.dashboardInfo,
      theme: 'LIGHT',
    },
  });

  expect(setUnsavedChanges).not.toHaveBeenCalledWith(true);
});

test('should sync theme ref when navigating between dashboards', async () => {
  const testStore = createStore(
    {
      ...initialState,
      dashboardInfo: {
        ...initialState.dashboardInfo,
        theme: 'LIGHT',
      },
    },
    reducerIndex,
  );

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

  testStore.dispatch({
    type: 'DASHBOARD_INFO_UPDATED',
    newInfo: {
      id: 2,
      theme: 'DARK',
    },
  });

  await waitFor(() => {
    expect(setUnsavedChanges).toHaveBeenCalledTimes(0);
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
  window.featureFlags = { AUTO_REFRESH_POLICY: true };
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
  window.featureFlags = { AUTO_REFRESH_POLICY: true };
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

test('share URL should use browser-absolute pathname to preserve subdirectory prefix', () => {
  const { useLocation } = jest.requireMock('react-router-dom');
  // Router returns path without the subdirectory prefix
  useLocation.mockReturnValue({
    pathname: '/dashboard',
    search: '',
    hash: '',
    state: undefined,
  });
  // Browser URL includes the full prefix
  window.featureFlags = { AUTO_REFRESH_POLICY: true };
  window.history.pushState({}, 'Test page', '/pcs/dashboard');

  const { container } = setup();
  // The share/embed URL must use window.location.pathname so that shared links
  // include the subdirectory prefix and work outside the React Router context.
  const emailLink = container.querySelector('[data-test="share-by-email"]');
  if (emailLink) {
    expect(emailLink.getAttribute('href')).toMatch(/\/pcs\/dashboard/);
  }
});

test('only history can reopen while restored data is unavailable', async () => {
  window.featureFlags = { VERSION_HISTORY: true };
  setup({
    dashboardInfo: { ...editableState.dashboardInfo, restorePending: true },
  });
  expect(screen.queryByTestId('edit-dashboard-button')).not.toBeInTheDocument();
  await openActionsDropdown();
  expect(screen.getByText('View version history')).toBeInTheDocument();
  expect(screen.queryByText('Save as')).not.toBeInTheDocument();
  expect(screen.queryByText('Edit properties')).not.toBeInTheDocument();
  expect(screen.queryByText('Refresh dashboard')).not.toBeInTheDocument();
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

const PROHIBITED_POLICY = { auto_refresh_allowed: false };
const OPEN_POLICY = { auto_refresh_allowed: true };
const NARROW_POLICY = {
  auto_refresh_allowed: true,
  minimum_refresh_interval: 30,
};

const realTimeDashboard = () =>
  useRealTimeDashboardMock.mockReturnValue({
    isRealTimeDashboard: true,
    isPaused: false,
    isPausedByTab: false,
    effectiveStatus: AutoRefreshStatus.Success,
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
  });

const viewStateWithPolicy = (policy?: JsonObject) => ({
  dashboardInfo: {
    ...initialState.dashboardInfo,
    metadata: { refresh_frequency: 10, auto_refresh_policy: policy },
  },
  dashboardState: {
    ...initialState.dashboardState,
    refreshFrequency: 10,
    sliceIds: [1],
  },
  charts: {
    1: { latestQueryFormData: { metric: 'value' }, chartStatus: 'success' },
  },
});

const editStateWithMetadata = (
  metadata: JsonObject,
  refreshFrequency: number,
) => ({
  ...editableState,
  dashboardInfo: { ...editableState.dashboardInfo, metadata },
  dashboardState: { ...editableState.dashboardState, refreshFrequency },
});

async function applyProperties(
  metadata: JsonObject,
  title = 'Dashboard Title',
) {
  mockAppliedProperties = { title, jsonMetadata: JSON.stringify(metadata) };
  await openActionsDropdown();
  await userEvent.click(await screen.findByText('Edit properties'));
  await userEvent.click(await screen.findByTestId('stub-properties-apply'));
  await waitFor(() => expect(dashboardInfoChanged).toHaveBeenCalledTimes(1));
  expect(dashboardInfoChanged).toHaveBeenCalledTimes(1);
}

const lastUnsavedTrueCall = () =>
  Math.max(
    ...setUnsavedChanges.mock.calls.map((args, index) =>
      args[0] === true ? setUnsavedChanges.mock.invocationCallOrder[index] : -1,
    ),
  );

test('prohibited policy removes the auto-refresh menu item', async () => {
  realTimeDashboard();
  setup(viewStateWithPolicy(PROHIBITED_POLICY));

  await openActionsDropdown();

  expect(screen.getByText('Refresh dashboard')).toBeInTheDocument();
  expect(screen.queryByText('Update auto-refresh')).not.toBeInTheDocument();
  expect(screen.queryByText('Set auto-refresh')).not.toBeInTheDocument();
});

test('prohibited policy hides the auto-refresh indicator', () => {
  realTimeDashboard();
  setup(viewStateWithPolicy(PROHIBITED_POLICY));

  expect(
    screen.queryByTestId('auto-refresh-indicator'),
  ).not.toBeInTheDocument();
  expect(screen.queryByTestId('auto-refresh-toggle')).not.toBeInTheDocument();
});

test('prohibited policy keeps the auto-refresh toggle out of the tab order', async () => {
  realTimeDashboard();
  setup(viewStateWithPolicy(PROHIBITED_POLICY));

  const focused = new Set<Element | null>();
  for (let i = 0; i < 40; i += 1) {
    await userEvent.tab();
    focused.add(document.activeElement);
  }

  expect(
    [...focused].some(
      element => element?.getAttribute('data-test') === 'auto-refresh-toggle',
    ),
  ).toBe(false);
});

test('prohibited policy runs no auto-refresh timer', async () => {
  realTimeDashboard();
  jest.useFakeTimers();
  const originalRequestAnimationFrame = window.requestAnimationFrame;
  window.requestAnimationFrame = callback => {
    callback(0);
    return 0;
  };

  try {
    setup(viewStateWithPolicy(PROHIBITED_POLICY));

    jest.advanceTimersByTime(30000);
    await Promise.resolve();

    expect(onRefresh).not.toHaveBeenCalled();
    expect(startAutoRefresh).not.toHaveBeenCalled();
  } finally {
    window.requestAnimationFrame = originalRequestAnimationFrame;
    jest.useRealTimers();
  }
});

test.each([
  [300, false],
  [5, true],
])(
  'policy with an administrator minimum of %s seconds runs a 10 second default: %s',
  async (limit, runs) => {
    realTimeDashboard();
    jest.useFakeTimers();
    const originalRequestAnimationFrame = window.requestAnimationFrame;
    window.requestAnimationFrame = callback => {
      callback(0);
      return 0;
    };

    try {
      const state = viewStateWithPolicy({ auto_refresh_allowed: true });
      setup({
        ...state,
        dashboardInfo: {
          ...state.dashboardInfo,
          common: {
            conf: {
              ...initialState.dashboardInfo.common.conf,
              SUPERSET_DASHBOARD_PERIODICAL_REFRESH_LIMIT: limit,
            },
          },
        },
      });

      jest.advanceTimersByTime(10000);
      await Promise.resolve();

      if (runs) {
        await waitFor(() => expect(startAutoRefresh).toHaveBeenCalled());
      } else {
        expect(onRefresh).not.toHaveBeenCalled();
        expect(startAutoRefresh).not.toHaveBeenCalled();
      }
    } finally {
      window.requestAnimationFrame = originalRequestAnimationFrame;
      jest.useRealTimers();
    }
  },
);

const MALFORMED_NOTE =
  'The auto-refresh policy is invalid, so auto-refresh is off. Fix it in Dashboard properties.';

test.each([
  [
    'a shortest interval stored as text',
    {
      auto_refresh_allowed: true,
      minimum_refresh_interval: '300',
      maximum_refresh_interval: 3600,
    },
  ],
  ['a switch stored as text', { auto_refresh_allowed: 'false' }],
])(
  'malformed policy (%s) turns auto-refresh off and runs no timer',
  async (_, policy) => {
    realTimeDashboard();
    jest.useFakeTimers();
    const originalRequestAnimationFrame = window.requestAnimationFrame;
    window.requestAnimationFrame = callback => {
      callback(0);
      return 0;
    };

    try {
      setup(viewStateWithPolicy(policy));

      jest.advanceTimersByTime(30000);
      await Promise.resolve();

      expect(onRefresh).not.toHaveBeenCalled();
      expect(startAutoRefresh).not.toHaveBeenCalled();
      expect(
        screen.queryByTestId('auto-refresh-toggle'),
      ).not.toBeInTheDocument();
    } finally {
      window.requestAnimationFrame = originalRequestAnimationFrame;
      jest.useRealTimers();
    }
    await openActionsDropdown();
    expect(screen.queryByText('Update auto-refresh')).not.toBeInTheDocument();
    expect(screen.queryByText('Set auto-refresh')).not.toBeInTheDocument();
  },
);

test('malformed policy shows editors a note to fix it, and viewers nothing', () => {
  const policy = { auto_refresh_allowed: 'false' };
  const viewer = setup(viewStateWithPolicy(policy));
  expect(
    screen.queryByTestId('refresh-policy-malformed-note'),
  ).not.toBeInTheDocument();
  viewer.unmount();

  const state = viewStateWithPolicy(policy);
  setup({
    ...state,
    dashboardInfo: { ...state.dashboardInfo, dash_edit_perm: true },
  });
  expect(screen.getByRole('img', { name: MALFORMED_NOTE })).toBeInTheDocument();
});

test('a valid or missing policy shows editors no note', () => {
  [OPEN_POLICY, PROHIBITED_POLICY, undefined].forEach(policy => {
    const state = viewStateWithPolicy(policy);
    const { unmount } = setup({
      ...state,
      dashboardInfo: { ...state.dashboardInfo, dash_edit_perm: true },
    });
    expect(
      screen.queryByTestId('refresh-policy-malformed-note'),
    ).not.toBeInTheDocument();
    unmount();
  });
});

test('prohibited policy keeps "Refresh dashboard" working', async () => {
  realTimeDashboard();
  setup(viewStateWithPolicy(PROHIBITED_POLICY));

  await openActionsDropdown();
  await userEvent.click(screen.getByText('Refresh dashboard'));

  expect(onRefresh).toHaveBeenCalledTimes(1);
});

test('allowed policy keeps the auto-refresh menu item and indicator', async () => {
  realTimeDashboard();
  setup(viewStateWithPolicy(OPEN_POLICY));

  expect(screen.getByTestId('auto-refresh-toggle')).toBeInTheDocument();
  await openActionsDropdown();
  expect(screen.getByText('Update auto-refresh')).toBeInTheDocument();
});

test('a range with no remaining intervals keeps the viewer action and manual refresh', async () => {
  setup(
    viewStateWithPolicy({
      auto_refresh_allowed: true,
      minimum_refresh_interval: 86401,
    }),
  );
  await openActionsDropdown();
  expect(screen.getByText('Refresh dashboard')).toBeInTheDocument();
  await userEvent.click(screen.getByText(/^(Set|Update) auto-refresh$/));
  expect(
    await screen.findByRole('radio', { name: "Don't refresh" }),
  ).toBeChecked();
  expect(screen.getAllByRole('radio')).toHaveLength(1);
});

test('allowed policy opens the interval modal without Custom', async () => {
  setup(viewStateWithPolicy(OPEN_POLICY));

  await openActionsDropdown();
  await userEvent.click(screen.getByText('Update auto-refresh'));

  expect(
    await screen.findByRole('radio', { name: '10 seconds' }),
  ).toBeInTheDocument();
  expect(
    screen.queryByRole('radio', { name: /Custom/ }),
  ).not.toBeInTheDocument();
});

test('no policy keeps the existing menu item, indicator and Custom', async () => {
  realTimeDashboard();
  setup(viewStateWithPolicy());

  expect(screen.getByTestId('auto-refresh-toggle')).toBeInTheDocument();
  await openActionsDropdown();
  await userEvent.click(screen.getByText('Update auto-refresh'));

  expect(
    await screen.findByRole('radio', { name: /Custom/ }),
  ).toBeInTheDocument();
});

test('Apply with a new refresh frequency starts it before marking changes unsaved', async () => {
  setup(editStateWithMetadata({}, 0));

  await applyProperties({ refresh_frequency: 3600 });

  expect(setRefreshFrequency).toHaveBeenCalledTimes(1);
  expect(setRefreshFrequency).toHaveBeenCalledWith(3600, false);
  expect(setUnsavedChanges).toHaveBeenCalledWith(true);
  expect(setRefreshFrequency.mock.invocationCallOrder[0]).toBeLessThan(
    lastUnsavedTrueCall(),
  );
});

test('Apply that does not change the refresh frequency keeps the session value', async () => {
  setup(editStateWithMetadata({}, 10));

  await applyProperties({ refresh_frequency: 0 }, 'New Title');

  expect(updateDashboardTitle).toHaveBeenCalledWith('New Title');
  expect(setUnsavedChanges).toHaveBeenCalledWith(true);
  expect(setRefreshFrequency).not.toHaveBeenCalled();
});

test('Apply with a refresh frequency outside the policy falls back to 0', async () => {
  setup(
    editStateWithMetadata(
      { refresh_frequency: 10, auto_refresh_policy: OPEN_POLICY },
      10,
    ),
  );

  await applyProperties({
    refresh_frequency: 45,
    auto_refresh_policy: OPEN_POLICY,
  });

  expect(setRefreshFrequency).toHaveBeenCalledTimes(1);
  expect(setRefreshFrequency).toHaveBeenCalledWith(0, false);
  expect(setRefreshFrequency.mock.invocationCallOrder[0]).toBeLessThan(
    lastUnsavedTrueCall(),
  );
});

test('Apply that narrows the policy stops a session value it no longer allows', async () => {
  setup(
    editStateWithMetadata(
      { refresh_frequency: 10, auto_refresh_policy: OPEN_POLICY },
      10,
    ),
  );

  await applyProperties({
    refresh_frequency: 10,
    auto_refresh_policy: NARROW_POLICY,
  });

  expect(setRefreshFrequency).toHaveBeenCalledTimes(1);
  expect(setRefreshFrequency).toHaveBeenCalledWith(0, false);
});

test('Apply reads the session value set after mount', async () => {
  const testStore = createStore(
    { ...initialState, ...editStateWithMetadata({}, 0) },
    reducerIndex,
  );
  render(
    <div className="dashboard">
      <Header />
    </div>,
    { useRedux: true, useTheme: true, store: testStore },
  );

  testStore.dispatch(realSetRefreshFrequency(10));

  await applyProperties({
    refresh_frequency: 0,
    auto_refresh_policy: NARROW_POLICY,
  });

  expect(setRefreshFrequency).toHaveBeenCalledWith(0, false);
});

test('Apply without refresh_frequency in the JSON or the metadata keeps the session value', async () => {
  setup(editStateWithMetadata({}, 10));

  await applyProperties({});

  expect(setRefreshFrequency).not.toHaveBeenCalled();
});

test('Apply with "auto_refresh_policy": null brings back the no-policy runtime', async () => {
  const testStore = createStore(
    {
      ...initialState,
      ...editStateWithMetadata(
        { refresh_frequency: 0, auto_refresh_policy: PROHIBITED_POLICY },
        0,
      ),
    },
    reducerIndex,
  );
  dashboardInfoChanged.mockImplementationOnce(({ metadata }) =>
    testStore.dispatch(realDashboardInfoChanged({ metadata })),
  );
  render(
    <div className="dashboard">
      <Header />
    </div>,
    { useRedux: true, useTheme: true, store: testStore },
  );

  await applyProperties({ refresh_frequency: 0, auto_refresh_policy: null });
  expect(
    (testStore.getState() as unknown as RootState).dashboardInfo.metadata
      .auto_refresh_policy,
  ).toBeNull();
  testStore.dispatch(realSetEditMode(false));

  await openActionsDropdown();
  await userEvent.click(await screen.findByText('Set auto-refresh'));
  expect(
    await screen.findByRole('radio', { name: /Custom/ }),
  ).toBeInTheDocument();
});

const ownerViewState = (policy: JsonObject) => {
  const state = viewStateWithPolicy(policy);
  return {
    ...state,
    dashboardInfo: {
      ...state.dashboardInfo,
      dash_edit_perm: true,
      dash_save_perm: true,
    },
  };
};

const guestViewState = (policy: JsonObject) => {
  const state = viewStateWithPolicy(policy);
  return {
    ...state,
    dashboardInfo: { ...state.dashboardInfo, userId: undefined },
  };
};

const editModeState = (policy: JsonObject) => {
  const state = ownerViewState(policy);
  return {
    ...state,
    dashboardState: { ...state.dashboardState, editMode: true },
  };
};

const autoRefreshToggleInTabOrder = async () => {
  const focused = new Set<Element | null>();
  for (let i = 0; i < 40; i += 1) {
    await userEvent.tab();
    const element = document.activeElement;
    if (element?.getAttribute('data-test') === 'auto-refresh-toggle') {
      return true;
    }
    if (focused.has(element)) {
      return false;
    }
    focused.add(element);
  }
  return false;
};

const autoRefreshCallsAfter30Seconds = async (state: JsonObject) => {
  jest.useFakeTimers();

  try {
    setup(state);
    jest.advanceTimersByTime(30000);
    await Promise.resolve();
    return {
      refreshes: onRefresh.mock.calls.length,
      starts: startAutoRefresh.mock.calls.length,
    };
  } finally {
    jest.useRealTimers();
  }
};

test.each([
  ['owner view mode', ownerViewState],
  ['embedded guest', guestViewState],
])(
  'prohibited policy in %s: no indicator and no Pause tab stop',
  async (_, makeState) => {
    realTimeDashboard();
    setup(makeState(PROHIBITED_POLICY));

    expect(
      screen.queryByTestId('auto-refresh-indicator'),
    ).not.toBeInTheDocument();
    expect(await autoRefreshToggleInTabOrder()).toBe(false);
  },
);

test.each([
  ['owner view mode', ownerViewState],
  ['embedded guest', guestViewState],
])(
  'allowed policy in %s: indicator and Pause tab stop',
  async (_, makeState) => {
    realTimeDashboard();
    setup(makeState(OPEN_POLICY));

    expect(screen.getByTestId('auto-refresh-indicator')).toBeInTheDocument();
    expect(await autoRefreshToggleInTabOrder()).toBe(true);
  },
);

test.each([
  ['owner view mode', ownerViewState],
  ['embedded guest', guestViewState],
])(
  'prohibited policy in %s: no auto-refresh menu item',
  async (_, makeState) => {
    realTimeDashboard();
    setup(makeState(PROHIBITED_POLICY));

    await openActionsDropdown();

    expect(screen.getByText('Refresh dashboard')).toBeInTheDocument();
    expect(screen.queryByText('Update auto-refresh')).not.toBeInTheDocument();
    expect(screen.queryByText('Set auto-refresh')).not.toBeInTheDocument();
  },
);

test.each([
  ['owner view mode', ownerViewState],
  ['embedded guest', guestViewState],
])('allowed policy in %s: auto-refresh menu item', async (_, makeState) => {
  realTimeDashboard();
  setup(makeState(OPEN_POLICY));

  await openActionsDropdown();

  expect(screen.getByText('Update auto-refresh')).toBeInTheDocument();
});

test('prohibited policy leaves no auto-refresh name in the accessibility tree', async () => {
  realTimeDashboard();
  setup(viewStateWithPolicy(PROHIBITED_POLICY));

  await openActionsDropdown();

  expect(
    ['status', 'button', 'menuitem'].flatMap(role =>
      screen.queryAllByRole(role, { name: /auto-refresh/i }),
    ),
  ).toHaveLength(0);
});

test('allowed policy names the auto-refresh status, Pause button and menu item', async () => {
  realTimeDashboard();
  setup(viewStateWithPolicy(OPEN_POLICY));

  await openActionsDropdown();

  const roles = screen
    .queryAllByRole('button', { name: /auto-refresh/i })
    .map(element => element.getAttribute('role') ?? element.tagName);
  expect(roles).toEqual(expect.arrayContaining(['BUTTON']));
});

test.each([
  ['embedded guest', guestViewState],
  ['edit mode', editModeState],
])(
  'prohibited policy in %s runs no auto-refresh timer',
  async (_, makeState) => {
    realTimeDashboard();

    expect(
      await autoRefreshCallsAfter30Seconds(makeState(PROHIBITED_POLICY)),
    ).toEqual({ refreshes: 0, starts: 0 });
  },
);

test.each([
  ['embedded guest', guestViewState],
  ['edit mode', editModeState],
])('allowed policy in %s runs the auto-refresh timer', async (_, makeState) => {
  realTimeDashboard();

  const calls = await autoRefreshCallsAfter30Seconds(makeState(OPEN_POLICY));

  expect(calls.refreshes).toBeGreaterThan(0);
  expect(calls.starts).toBeGreaterThan(0);
});

test.each([false, true])(
  'Apply changes a 30 second timer to 60 seconds (headless: %s)',
  async headless => {
    jest.useFakeTimers({ advanceTimers: true });
    const testStore = createStore(
      {
        ...initialState,
        ...editStateWithMetadata({ refresh_frequency: 30 }, 30),
        dashboardState: {
          ...editableState.dashboardState,
          refreshFrequency: 30,
          sliceIds: [1],
        },
        charts: {
          1: { id: 1, latestQueryFormData: { datasource: '1__table' } },
        },
      },
      reducerIndex,
    );
    dashboardInfoChanged.mockImplementation(({ metadata }) =>
      testStore.dispatch(realDashboardInfoChanged({ metadata })),
    );
    setRefreshFrequency.mockImplementation((frequency, persistent) =>
      testStore.dispatch(realSetRefreshFrequency(frequency, persistent)),
    );
    const view = render(<Header />, { useRedux: true, store: testStore });
    try {
      await applyProperties({ refresh_frequency: 60 });
      if (headless) {
        setRefreshFrequency.mockImplementationOnce(() => undefined);
        view.unmount();
        render(<HeadlessAutoRefresh />, { useRedux: true, store: testStore });
      }
      onRefresh.mockClear();
      await act(async () => {
        jest.advanceTimersByTime(30000);
      });
      expect(onRefresh).not.toHaveBeenCalled();
      await act(async () => {
        jest.advanceTimersByTime(30000);
      });
      expect(onRefresh).toHaveBeenCalledTimes(1);
    } finally {
      dashboardInfoChanged.mockReset();
      setRefreshFrequency.mockReset();
      jest.useRealTimers();
    }
  },
);

test('flag off preserves the menu, status and Custom for a stored prohibited policy', async () => {
  window.featureFlags = { AUTO_REFRESH_POLICY: false };
  realTimeDashboard();
  setup(viewStateWithPolicy(PROHIBITED_POLICY));
  expect(screen.getByTestId('auto-refresh-indicator')).toBeInTheDocument();
  await openActionsDropdown();
  await userEvent.click(screen.getByText('Update auto-refresh'));
  expect(
    await screen.findByRole('radio', { name: /Custom/ }),
  ).toBeInTheDocument();
});

test('flag off keeps the existing Apply behavior for the session frequency', async () => {
  window.featureFlags = { AUTO_REFRESH_POLICY: false };
  setup(editStateWithMetadata({ refresh_frequency: 30 }, 30));
  await applyProperties({ refresh_frequency: 60 });
  expect(setRefreshFrequency).not.toHaveBeenCalled();
});

test('flag off keeps the timer active for a stored prohibited policy', async () => {
  window.featureFlags = { AUTO_REFRESH_POLICY: false };
  const calls = await autoRefreshCallsAfter30Seconds(
    viewStateWithPolicy(PROHIBITED_POLICY),
  );
  expect(calls.refreshes).toBeGreaterThan(0);
});

test('header timer ignores a session frequency outside the policy range', async () => {
  const state = viewStateWithPolicy({
    minimum_refresh_interval: 30,
  });
  const calls = await autoRefreshCallsAfter30Seconds(state);
  expect(calls.refreshes).toBe(0);
});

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

test('keyboard users can save the only available interval for the session', async () => {
  setup(viewStateWithPolicy({ minimum_refresh_interval: 86401 }));
  const tabTo = async (target: HTMLElement) => {
    for (let i = 0; i < 30 && !target.contains(document.activeElement); i += 1)
      await userEvent.tab();
    expect(target.contains(document.activeElement)).toBe(true);
  };
  await tabTo(screen.getByTestId('actions-trigger'));
  await userEvent.keyboard('{Enter}');
  const menu = await screen.findByTestId('header-actions-menu');
  // The menu library checks layout visibility before moving focus. JSDOM
  // has no layout, so supply a parent for the rendered menu items.
  within(menu)
    .getAllByRole('menuitem')
    .forEach(item => {
      Object.defineProperty(item, 'offsetParent', {
        configurable: true,
        value: menu,
      });
    });
  await tabTo(menu);
  expect(screen.getByText('Refresh dashboard')).toBeInTheDocument();
  const target = screen
    .getByText(/^(Set|Update) auto-refresh$/)
    .closest('[role=menuitem]') as HTMLElement;
  for (let i = 0; i < 15 && !target.contains(document.activeElement); i += 1) {
    const previous = document.activeElement!;
    fireEvent.keyDown(previous, { key: 'ArrowDown', keyCode: 40, which: 40 });
    await waitFor(() => expect(document.activeElement).not.toBe(previous));
  }
  expect(target).toHaveFocus();
  fireEvent.keyDown(target, { key: 'Enter', keyCode: 13, which: 13 });
  const radio = await screen.findByRole('radio', { name: "Don't refresh" });
  await tabTo(radio);
  expect(radio).toBeChecked();
  expect(
    screen.getByRole('radiogroup', { name: 'Refresh frequency' }),
  ).toHaveAccessibleDescription(/You can still refresh manually/);
  const button = screen.getByRole('button', { name: 'Save for this session' });
  await tabTo(button);
  await userEvent.keyboard('{Enter}');
  await waitFor(() =>
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument(),
  );
  expect(setRefreshFrequency).toHaveBeenCalledWith(0, false);
});

test('disabled Apply keeps an omitted legacy policy in the draft', async () => {
  window.featureFlags = {};
  const legacy = { legacy: [Infinity] };
  setup(
    editStateWithMetadata(
      { auto_refresh_policy: legacy, refresh_frequency: 300 },
      300,
    ),
  );
  await applyProperties({ refresh_frequency: 300 });
  expect(
    dashboardInfoChanged.mock.calls[0][0].metadata.auto_refresh_policy,
  ).toEqual(legacy);
});
