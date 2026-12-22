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
import createMockStore from 'redux-mock-store';
import type { QueryFormData } from '@superset-ui/core';
import thunk from 'redux-thunk';
import { bindActionCreators } from 'redux';
import { act } from 'react';

import {
  fireEvent,
  render,
  userEvent,
  waitFor,
  within,
} from 'spec/helpers/testing-library';
import fetchMock from 'fetch-mock';
import RealAsyncSelect from '@superset-ui/core/components/Select/AsyncSelect';
import type {
  SelectValue,
  SelectOptionsPagePromise,
} from '@superset-ui/core/components/Select';

import * as saveModalActions from 'src/explore/actions/saveModalActions';
import { hydrateExplore } from 'src/explore/actions/hydrateExplore';
import { exploreInitialData } from 'src/explore/fixtures';
import type { ExplorePageState } from 'src/explore/types';
import SaveModal, {
  createRedirectParams,
  addChartToDashboard,
} from 'src/explore/components/SaveModal';
import { CHART_WIDTH } from 'src/dashboard/constants';
import { GRID_COLUMN_COUNT } from 'src/dashboard/util/constants';

jest.mock('src/utils/getBootstrapData', () => ({
  __esModule: true,
  default: jest.fn(() => ({
    common: {
      user_subjects: [1],
    },
  })),
}));

// Captures the AsyncSelect `options` loader (SaveModal's loadDashboards) so
// tests can invoke it directly and assert on the request it issues.
let mockLoadDashboards: SelectOptionsPagePromise | undefined;

jest.mock('@superset-ui/core/components/Select', () => ({
  ...jest.requireActual('@superset-ui/core/components/Select/AsyncSelect'),
  AsyncSelect: ({
    onChange,
    options,
    value,
  }: {
    onChange: (val: SelectValue) => void;
    options?: SelectOptionsPagePromise;
    value?: { label?: string } | null;
  }) => {
    mockLoadDashboards = options;
    return (
      <input
        data-test="mock-async-select"
        // Surfaces the currently selected label so tests can assert on what
        // the user actually sees, rather than only on side-effect requests.
        value={value?.label ?? ''}
        onChange={({ target: { value: newValue } }) =>
          onChange({ label: newValue, value: newValue })
        }
      />
    );
  },
}));

jest.mock('@superset-ui/core/components/TreeSelect', () => ({
  TreeSelect: ({
    onChange,
    disabled,
  }: {
    onChange: (val: any) => void;
    disabled?: boolean;
  }) => (
    <input
      data-test="mock-tree-select"
      disabled={disabled}
      onChange={({ target: { value } }) => onChange(value)}
    />
  ),
}));

const middlewares = [thunk];
const mockStore = createMockStore(middlewares);
const initialState = {
  chart: {},
  saveModal: {
    dashboards: [],
    isVisible: true,
  },
  explore: {
    can_add: true,
    datasource: {},
    slice: {
      slice_id: 1,
      slice_name: 'title',
      editors: [{ id: 1 }],
    },
    alert: null,
  },
  user: {
    userId: 1,
  },
};

const initialStore = mockStore(initialState);

const defaultProps = {
  addDangerToast: jest.fn(),
  onHide: () => ({}),
  actions: bindActionCreators(saveModalActions as any, (arg: any) => {
    if (typeof arg === 'function') {
      return arg(jest.fn);
    }
    return arg;
  }),
  form_data: { datasource: '107__table', url_params: { foo: 'bar' } },
};

const mockEvent = {
  target: {
    value: 'mock event target',
  },
  value: 10,
};

const queryStore = mockStore({
  chart: {},
  saveModal: {
    dashboards: [],
    isVisible: true,
  },
  explore: {
    datasource: { name: 'test', type: 'query' },
    slice: null,
    alert: null,
  },
  user: {
    userId: 1,
  },
});

const fetchChartEndpoint = `glob:*/api/v1/chart/${1}*`;
const fetchDashboardEndpoint = `glob:*/api/v1/dashboard/*`;
const recentDashboardKey = 'save_chart_recent_dashboard';

const registerDefaultRoutes = () => {
  fetchMock.get(fetchChartEndpoint, { id: 1, dashboards: [1] });
  // GET /api/v1/dashboard/<id> returns a single object, not a list.
  fetchMock.get(fetchDashboardEndpoint, {
    result: { id: mockEvent.value, dashboard_title: 'dashboard title' },
  });
};

beforeEach(() => {
  registerDefaultRoutes();
});

// Guaranteed teardown so per-test route overrides can never leak into later
// tests, even if an assertion fails before any inline cleanup would run.
afterEach(() => {
  fetchMock.removeRoutes();
  fetchMock.clearHistory();
  mockLoadDashboards = undefined;
  sessionStorage.removeItem(recentDashboardKey);
});

const setup = (
  props: Record<string, any> = defaultProps,
  store = initialStore,
) =>
  render(<SaveModal {...(props as any)} />, {
    useRouter: true,
    store,
  });

test('renders a Modal with the right set of components', () => {
  const { getByRole, getByTestId } = setup();
  expect(getByRole('dialog', { name: 'Save chart' })).toBeInTheDocument();
  expect(getByRole('radio', { name: 'Save (Overwrite)' })).toBeInTheDocument();
  expect(getByRole('radio', { name: 'Save as...' })).toBeInTheDocument();
  expect(
    within(getByTestId('save-modal-footer')).getAllByRole('button'),
  ).toHaveLength(3);
});

test('renders the right footer buttons', () => {
  const { getByTestId } = setup();
  expect(
    within(getByTestId('save-modal-footer')).getByRole('button', {
      name: 'Cancel',
    }),
  ).toBeInTheDocument();
  expect(
    within(getByTestId('save-modal-footer')).getByRole('button', {
      name: 'Save & go to dashboard',
    }),
  ).toBeInTheDocument();
  expect(
    within(getByTestId('save-modal-footer')).getByRole('button', {
      name: 'Save',
    }),
  ).toBeInTheDocument();
});

test('requires a non-blank chart name for both save actions', () => {
  const { getByRole, getByTestId } = setup({}, queryStore);
  fireEvent.click(getByRole('radio', { name: 'Save as...' }));
  fireEvent.change(getByTestId('mock-async-select'), {
    target: { value: 'New dashboard' },
  });
  const chartName = getByTestId('new-chart-name');
  const save = getByRole('button', { name: 'Save' });
  const saveAndGo = getByRole('button', { name: 'Save & go to dashboard' });

  fireEvent.change(chartName, { target: { value: ' \u00A0\uFEFF' } });
  expect(chartName).toHaveAttribute('aria-invalid', 'true');
  expect(chartName).toHaveAccessibleDescription('Chart name is required');
  expect(save).toBeDisabled();
  expect(saveAndGo).toBeDisabled();

  fireEvent.change(chartName, { target: { value: '  Chart name  ' } });
  expect(save).toBeEnabled();
  expect(saveAndGo).toBeEnabled();
});

test('requires a non-blank name for a pasted new dashboard', async () => {
  const selectModule = jest.requireMock<
    typeof import('@superset-ui/core/components/Select')
  >('@superset-ui/core/components/Select');
  const dashboardSelectMock = jest
    .spyOn(selectModule, 'AsyncSelect')
    .mockImplementation(props => <RealAsyncSelect {...props} />);

  try {
    fetchMock.removeRoutes();
    fetchMock.get('glob:*/api/v1/dashboard/?q=*', {
      result: [{ id: 1, dashboard_title: 'Existing dashboard' }],
      count: 1,
    });

    const { getByRole, findByRole, getByTestId, getByLabelText, queryByText } =
      setup({}, queryStore);
    fireEvent.change(getByTestId('new-chart-name'), {
      target: { value: 'Chart name' },
    });
    const dashboardSelect = getByRole('combobox', {
      name: 'Select a dashboard',
    });
    const save = getByRole('button', { name: 'Save' });
    const saveAndGo = getByRole('button', { name: 'Save & go to dashboard' });
    expect(save).toBeEnabled();

    await userEvent.click(dashboardSelect);
    await findByRole('option', { name: 'Existing dashboard' });
    fireEvent.paste(dashboardSelect, {
      clipboardData: { getData: () => ' \u00A0\uFEFF' },
    });
    await waitFor(() =>
      expect(dashboardSelect).toHaveAccessibleDescription(
        'You must pick a name for the new dashboard',
      ),
    );
    expect(dashboardSelect).toHaveAttribute('aria-invalid', 'true');
    expect(
      queryByText('A new dashboard will be created.'),
    ).not.toBeInTheDocument();
    expect(save).toBeDisabled();
    expect(saveAndGo).toBeDisabled();

    await userEvent.click(getByLabelText('close-circle'));
    expect(save).toBeEnabled();
    expect(saveAndGo).toBeDisabled();

    fireEvent.paste(dashboardSelect, {
      clipboardData: { getData: () => 'New dashboard' },
    });
    await waitFor(() => expect(saveAndGo).toBeEnabled());
    expect(save).toBeEnabled();
  } finally {
    dashboardSelectMock.mockRestore();
  }
});

test('initializes chart name from current Explore slice name', () => {
  const previewSliceName = 'RENAMED - Bug Evidence';
  const savedSliceName = 'Most Populated Countries';
  const { getByTestId } = setup(
    {
      ...defaultProps,
      form_data: {
        ...defaultProps.form_data,
        slice_name: previewSliceName,
      },
      sliceName: previewSliceName,
    },
    mockStore({
      ...initialState,
      explore: {
        ...initialState.explore,
        slice: {
          ...initialState.explore.slice,
          slice_name: savedSliceName,
        },
      },
    }),
  );

  expect(getByTestId('new-chart-name')).toHaveValue(previewSliceName);
});

test('does not render a message when overriding', () => {
  const { getByRole, queryByRole } = setup();

  fireEvent.click(getByRole('radio', { name: 'Save (Overwrite)' }));
  expect(
    queryByRole('alert', { name: 'A new chart will be created.' }),
  ).not.toBeInTheDocument();
});

test('renders a message when saving as', () => {
  const { getByRole } = setup(
    {},
    mockStore({
      ...initialState,
      explore: {
        ...initialState.explore,
        slice: {
          ...initialState.explore.slice,
          is_managed_externally: true,
        },
      },
    }),
  );
  fireEvent.click(getByRole('radio', { name: 'Save as...' }));
  expect(getByRole('alert')).toHaveTextContent('A new chart will be created.');
});

test('renders a message when a new dashboard is selected', async () => {
  const { getByRole, getByTestId } = setup();

  const selection = getByTestId('mock-async-select');
  fireEvent.change(selection, { target: { value: 'Test new dashboard' } });

  expect(getByRole('alert')).toHaveTextContent(
    'A new dashboard will be created.',
  );
});

test('renders a message when saving as with new dashboard', () => {
  const { getByRole, getByTestId } = setup(
    {},
    mockStore({
      ...initialState,
      explore: {
        ...initialState.explore,
        slice: {
          ...initialState.explore.slice,
          is_managed_externally: true,
        },
      },
    }),
  );
  fireEvent.click(getByRole('radio', { name: 'Save as...' }));
  const selection = getByTestId('mock-async-select');
  fireEvent.change(selection, { target: { value: 'Test new dashboard' } });

  expect(getByRole('alert')).toHaveTextContent(
    'A new chart and dashboard will be created.',
  );
});

test('does not preselect an externally managed dashboard on mount', async () => {
  const dashboardId = 1;
  fetchMock.removeRoutes();
  fetchMock.get(fetchChartEndpoint, { id: 1, dashboards: [1] });
  fetchMock.get(`glob:*/api/v1/dashboard/${dashboardId}`, {
    result: {
      id: dashboardId,
      dashboard_title: 'Managed Dashboard',
      owners: [{ id: 1 }],
      is_managed_externally: true,
    },
  });

  const store = mockStore({
    ...initialState,
    explore: {
      ...initialState.explore,
      slice: {
        ...initialState.explore.slice,
        dashboards: [dashboardId],
      },
    },
  });

  const { queryByTestId } = setup(
    {
      ...defaultProps,
      dashboardId,
    },
    store,
  );

  await waitFor(() => {
    expect(
      fetchMock.callHistory.calls(`glob:*/api/v1/dashboard/${dashboardId}`),
    ).toHaveLength(1);
  });

  const selectInput = queryByTestId('mock-async-select') as HTMLInputElement;
  expect(selectInput).toBeInTheDocument();
  // Assert on what the user actually sees: the externally managed dashboard
  // must never appear as the selected value.
  expect(selectInput.value).toBe('');
  expect(
    fetchMock.callHistory.calls(`glob:*/api/v1/dashboard/${dashboardId}/tabs`),
  ).toHaveLength(0);
});

test.each([
  { hasDashboard: false, manualSelection: '', expected: '' },
  { hasDashboard: true, manualSelection: '', expected: 'Current dashboard' },
  {
    hasDashboard: true,
    manualSelection: 'New dashboard',
    expected: 'New dashboard',
  },
])(
  'recovers from a deleted recent dashboard with selection "$expected"',
  async ({ hasDashboard, manualSelection, expected }) => {
    const addDangerToast = jest.fn();
    sessionStorage.setItem(recentDashboardKey, '25');
    fetchMock.removeRoutes();
    let finishLookup = () => {};
    const pendingLookup = new Promise<void>(resolve => {
      finishLookup = resolve;
    });
    fetchMock.get('glob:*/api/v1/dashboard/25', async () => {
      await pendingLookup;
      return 404;
    });
    fetchMock.get('glob:*/api/v1/dashboard/42', {
      result: {
        id: 42,
        dashboard_title: 'Current dashboard',
        editors: [{ id: 1 }],
      },
    });
    fetchMock.get('glob:*/api/v1/dashboard/42/tabs', {
      result: { tab_tree: [] },
    });
    const { getByRole, getByTestId } = setup(
      { ...defaultProps, addDangerToast, sliceName: 'title' },
      mockStore({
        ...initialState,
        user: {
          ...initialState.user,
          username: 'dashboard-editor',
          permissions: {},
          roles: { Alpha: [['can_write', 'Dashboard']] },
        },
        explore: {
          ...initialState.explore,
          datasource: { type: 'table' },
          metadata: {
            dashboards: hasDashboard
              ? [{ id: 42, dashboard_title: 'Current dashboard' }]
              : [],
          },
        },
      }),
    );

    if (manualSelection) {
      fireEvent.change(getByTestId('mock-async-select'), {
        target: { value: manualSelection },
      });
    }

    await act(async () => {
      finishLookup();
      await fetchMock.callHistory.flush(true);
    });

    expect(sessionStorage.getItem(recentDashboardKey)).toBeNull();
    expect(getByTestId('mock-async-select')).toHaveValue(expected);
    expect(addDangerToast).not.toHaveBeenCalled();
    expect(getByRole('button', { name: 'Save' })).toBeEnabled();
  },
);

test('reports server errors while loading the recent dashboard', async () => {
  const addDangerToast = jest.fn();
  sessionStorage.setItem(recentDashboardKey, '25');
  fetchMock.removeRoutes();
  fetchMock.get('glob:*/api/v1/dashboard/25', 500);

  setup({ ...defaultProps, addDangerToast });

  await waitFor(() =>
    expect(addDangerToast).toHaveBeenCalledWith(
      'An error occurred while loading dashboard information.',
    ),
  );
  expect(sessionStorage.getItem(recentDashboardKey)).toBe('25');
});

test('loadDashboards includes is_managed_externally filter', async () => {
  const dashboardListEndpoint = `glob:*/api/v1/dashboard/?q=*`;

  fetchMock.removeRoutes();
  fetchMock.clearHistory();
  fetchMock.get(fetchChartEndpoint, { id: 1, dashboards: [1] });
  fetchMock.get(dashboardListEndpoint, {
    result: [{ id: 1, dashboard_title: 'Test' }],
    count: 1,
  });
  fetchMock.get(fetchDashboardEndpoint, {
    result: [{ id: 'id', dashboard_title: 'dashboard title' }],
  });

  setup();

  await waitFor(() => expect(mockLoadDashboards).toBeDefined());
  await mockLoadDashboards!('test', 0, 25);

  const calls = fetchMock.callHistory.calls(dashboardListEndpoint);
  const lastCall = calls[calls.length - 1];
  expect(lastCall.url).toContain('is_managed_externally');
});

test('disables overwrite option for new slice', () => {
  const { getByRole } = setup(
    {},
    mockStore({
      ...initialState,
      explore: {
        ...initialState.explore,
        slice: null,
      },
    }),
  );
  expect(getByRole('radio', { name: 'Save (Overwrite)' })).toBeDisabled();
});

test('defaults to Save As for new chart even when can_overwrite is true', () => {
  const { getByRole } = setup(
    {},
    mockStore({
      ...initialState,
      explore: {
        ...initialState.explore,
        slice: null,
        can_overwrite: true,
      },
    }),
  );
  expect(getByRole('radio', { name: 'Save (Overwrite)' })).toBeDisabled();
  expect(getByRole('radio', { name: 'Save as...' })).toBeChecked();
});

test('disables overwrite option for non-editor', () => {
  const { getByRole, getByText } = setup(
    {},
    mockStore({
      ...initialState,
      explore: {
        ...initialState.explore,
        slice: {
          ...initialState.explore.slice,
          editors: [{ id: 999 }],
        },
      },
    }),
  );
  expect(getByRole('radio', { name: 'Save (Overwrite)' })).toBeDisabled();
  expect(
    getByText(
      'Must be a chart editor to overwrite this chart. Save as a new chart instead.',
    ),
  ).toBeInTheDocument();
});

test('disables overwrite option for externally managed slice', () => {
  const { getByRole, getByText } = setup(
    {},
    mockStore({
      ...initialState,
      explore: {
        ...initialState.explore,
        slice: {
          ...initialState.explore.slice,
          is_managed_externally: true,
        },
      },
    }),
  );
  expect(getByRole('radio', { name: 'Save (Overwrite)' })).toBeDisabled();
  expect(
    getByText(
      "This chart is managed externally and can't be overwritten in Superset.",
    ),
  ).toBeInTheDocument();
});

test('enables overwrite option for admin non-editor', () => {
  const { getByRole } = setup(
    {},
    mockStore({
      ...initialState,
      user: {
        userId: 2,
        username: 'Admin2',
        roles: { Admin: Array(173) },
        permissions: {},
      },
    }),
  );
  expect(getByRole('radio', { name: 'Save (Overwrite)' })).toBeEnabled();
});

test('disables overwrite for an owner who is not an editor', () => {
  // Ownership alone does not confer overwrite. UpdateChartCommand gates on
  // raise_for_editorship, and is_editor resolves to admin or the user's
  // subjects intersected with editors/extra_editors -- owners are not
  // consulted -- so an owner who is not an editor is answered 403 by the API.
  // The modal previously enabled Save (Overwrite) for them anyway and only
  // surfaced the refusal after the request.
  //
  // editors is cleared explicitly: the shared fixture grants editorship to
  // subject 1, which would satisfy the gate by a different route and leave
  // this assertion passing whatever the owner handling did.
  const { getByRole } = setup(
    {},
    mockStore({
      ...initialState,
      explore: {
        ...initialState.explore,
        slice: {
          ...initialState.explore.slice,
          editors: [],
          owners: [{ id: 1 }],
        },
      },
      user: { userId: 1 },
    }),
  );
  expect(getByRole('radio', { name: 'Save (Overwrite)' })).toBeDisabled();
});

test('enables overwrite for an owner who is also an editor', () => {
  const { getByRole } = setup(
    {},
    mockStore({
      ...initialState,
      explore: {
        ...initialState.explore,
        slice: {
          ...initialState.explore.slice,
          editors: [{ id: 1 }],
          owners: [{ id: 1 }],
        },
      },
      user: { userId: 1 },
    }),
  );
  expect(getByRole('radio', { name: 'Save (Overwrite)' })).toBeEnabled();
});

test('updates slice name and selected dashboard', async () => {
  const dashboardId = mockEvent.value;
  const saveDataset = jest.fn().mockResolvedValue(undefined);
  const createDashboard = jest.fn().mockResolvedValue({ id: dashboardId });
  const saveSliceFailed = jest.fn();
  const setFormData = jest.fn();
  const createSlice = jest.fn().mockResolvedValue({ id: 1 });

  const { getByRole, getByTestId } = setup(
    {
      actions: {
        saveDataset,
        createDashboard,
        saveSliceFailed,
        setFormData,
        createSlice,
      },
    },
    queryStore,
  );

  fireEvent.change(getByTestId('new-chart-name'), mockEvent);
  fireEvent.change(getByTestId('new-dataset-name'), mockEvent);
  const selection = getByTestId('mock-async-select');
  fireEvent.change(selection, { target: { value: dashboardId } });

  expect(getByRole('button', { name: 'Save' })).toBeEnabled();

  fireEvent.click(getByRole('button', { name: 'Save' }));
  expect(saveDataset).toHaveBeenCalledWith(
    expect.objectContaining({
      datasourceName: mockEvent.target.value,
    }),
  );
  await waitFor(() =>
    expect(fetchMock.callHistory.calls(fetchDashboardEndpoint)).toHaveLength(1),
  );
  expect(fetchMock.callHistory.calls(fetchDashboardEndpoint)[0].url).toEqual(
    expect.stringContaining(`dashboard/${dashboardId}`),
  );
  expect(createSlice).toHaveBeenCalledWith(
    mockEvent.target.value,
    [dashboardId],
    expect.anything(),
  );
  // The form data is persisted before the Query is converted into a dataset,
  // so changeDatasource's rewrite is the last write to the store.
  expect(setFormData).toHaveBeenCalledTimes(1);
  expect(setFormData.mock.invocationCallOrder[0]).toBeLessThan(
    saveDataset.mock.invocationCallOrder[0],
  );
  expect(setFormData).toHaveBeenCalledWith(
    expect.not.objectContaining({ url_params: expect.anything() }),
  );
});

test('set dataset name when chart source is query', () => {
  const { getByTestId } = setup({}, queryStore);
  expect(getByTestId('new-dataset-name')).toHaveValue('test');
});

test('renders InfoTooltip icon next to Dataset Name label when datasource type is query', () => {
  const { getByTestId, getByText } = setup({}, queryStore);

  const datasetNameLabel = getByText('Dataset Name');
  expect(datasetNameLabel).toBeInTheDocument();

  const infoTooltip = getByTestId('info-tooltip-icon');
  expect(infoTooltip).toBeInTheDocument();

  const labelContainer = datasetNameLabel.parentElement;
  expect(labelContainer).toContainElement(infoTooltip);
});

test('createRedirectParams sets slice_id in the URLSearchParams', () => {
  const result = createRedirectParams(
    '?name=John&age=30',
    { id: 1 },
    'overwrite',
  );
  expect(result.get('slice_id')).toEqual('1');
  expect(result.get('save_action')).toEqual('overwrite');
});

test('createRedirectParams removes form_data_key from URL parameters', () => {
  // Test with form_data_key in the URL
  const urlWithFormDataKey = '?form_data_key=12345&other_param=value';
  const result = createRedirectParams(
    urlWithFormDataKey,
    { id: 1 },
    'overwrite',
  );

  // form_data_key should be removed
  expect(result.has('form_data_key')).toBe(false);
  // other parameters should remain
  expect(result.get('other_param')).toEqual('value');
  expect(result.get('slice_id')).toEqual('1');
  expect(result.get('save_action')).toEqual('overwrite');
});

test('disables tab selector when no dashboard selected', () => {
  const { getByRole, getByTestId } = setup();
  fireEvent.click(getByRole('radio', { name: 'Save as...' }));
  const tabSelector = getByTestId('mock-tree-select');
  expect(tabSelector).toBeInTheDocument();
  expect(tabSelector).toBeDisabled();
});

test('renders tab selector when saving as', async () => {
  const { getByRole, getByTestId } = setup();
  fireEvent.click(getByRole('radio', { name: 'Save as...' }));
  const selection = getByTestId('mock-async-select');
  fireEvent.change(selection, { target: { value: '1' } });
  const tabSelector = getByTestId('mock-tree-select');
  expect(tabSelector).toBeInTheDocument();
  expect(tabSelector).toBeDisabled();
});

test('chart placement logic finds row with available space', () => {
  // Test case 1: Row has space (8 + 4 = 12 <= 12)
  const positionJson1 = {
    tab1: {
      type: 'TABS',
      id: 'tab1',
      children: ['row1'],
    },
    row1: {
      type: 'ROW',
      id: 'row1',
      children: ['CHART-1'],
      meta: {},
    },
    'CHART-1': {
      type: 'CHART',
      id: 'CHART-1',
      meta: { width: 8 },
    },
  };

  // Test case 2: Row is full (12 + 4 = 16 > 12)
  const positionJson2 = {
    ...positionJson1,
    'CHART-1': {
      ...positionJson1['CHART-1'],
      meta: { width: 12 },
    },
  };

  // Test case 3: Multiple charts in row
  const positionJson3 = {
    tab1: {
      type: 'TABS',
      id: 'tab1',
      children: ['row1'],
    },
    row1: {
      type: 'ROW',
      id: 'row1',
      children: ['CHART-1', 'CHART-2'],
      meta: {},
    },
    'CHART-1': {
      type: 'CHART',
      id: 'CHART-1',
      meta: { width: 6 },
    },
    'CHART-2': {
      type: 'CHART',
      id: 'CHART-2',
      meta: { width: 4 },
    },
  };

  const findRowWithSpace = (
    positionJson: Record<string, any>,
    tabChildren: string[],
  ) => {
    for (const childKey of tabChildren) {
      const child = positionJson[childKey];
      if (child?.type === 'ROW') {
        const rowChildren = child.children || [];
        const totalWidth = rowChildren.reduce((sum: number, key: string) => {
          const component = positionJson[key];
          return sum + (component?.meta?.width || 0);
        }, 0);

        if (totalWidth + CHART_WIDTH <= GRID_COLUMN_COUNT) {
          return childKey;
        }
      }
    }
    return null;
  };

  // Test case 1: Should find row with space
  expect(findRowWithSpace(positionJson1, ['row1'])).toBe('row1');

  // Test case 2: Should not find row (full)
  expect(findRowWithSpace(positionJson2, ['row1'])).toBeNull();

  // Test case 3: Should not find row (6 + 4 = 10, adding 4 = 14 > 12)
  expect(findRowWithSpace(positionJson3, ['row1'])).toBeNull();
});

test('addChartToDashboard successfully adds chart to existing row with space', async () => {
  const dashboardId = 123;
  const chartId = 456;
  const tabId = 'TABS_ID';
  const sliceName = 'Test Chart';

  const positionJson = {
    [tabId]: {
      type: 'TABS',
      id: tabId,
      children: ['row1'],
    },
    row1: {
      type: 'ROW',
      id: 'row1',
      children: ['CHART-1'],
      meta: {},
    },
    'CHART-1': {
      type: 'CHART',
      id: 'CHART-1',
      meta: { width: 8, height: 50, chartId: 100 },
    },
  };

  const mockDashboard = {
    id: dashboardId,
    position_json: JSON.stringify(positionJson),
  };

  const { SupersetClient } = require('@superset-ui/core');
  const originalGet = SupersetClient.get;
  const originalPut = SupersetClient.put;

  SupersetClient.get = jest.fn().mockResolvedValueOnce({
    json: { result: mockDashboard },
  });

  SupersetClient.put = jest.fn().mockResolvedValueOnce({
    json: { result: mockDashboard },
  });

  const mockNanoid = jest.spyOn(require('nanoid'), 'nanoid');
  mockNanoid.mockReturnValue('test-id');

  try {
    await addChartToDashboard(dashboardId, chartId, tabId, sliceName);

    expect(SupersetClient.get).toHaveBeenCalledWith({
      endpoint: `/api/v1/dashboard/${dashboardId}`,
    });

    expect(SupersetClient.put).toHaveBeenCalledWith({
      endpoint: `/api/v1/dashboard/${dashboardId}`,
      headers: { 'Content-Type': 'application/json' },
      body: expect.stringContaining('position_json'),
    });

    const [[putCall]] = SupersetClient.put.mock.calls;
    const body = JSON.parse(putCall.body);
    const updatedPositionJson = JSON.parse(body.position_json);

    expect(updatedPositionJson[`CHART-${chartId}`]).toBeDefined();
    expect(updatedPositionJson[`CHART-${chartId}`].meta.chartId).toBe(chartId);
    expect(updatedPositionJson.row1.children).toContain(`CHART-${chartId}`);
  } finally {
    SupersetClient.get = originalGet;
    SupersetClient.put = originalPut;
    mockNanoid.mockRestore();
  }
});

test('addChartToDashboard creates new row when no existing row has space', async () => {
  const dashboardId = 123;
  const chartId = 456;
  const tabId = 'TABS_ID';
  const sliceName = 'Test Chart';

  const positionJson = {
    [tabId]: {
      type: 'TABS',
      id: tabId,
      children: ['row1'],
    },
    row1: {
      type: 'ROW',
      id: 'row1',
      children: ['CHART-1'],
      parents: ['ROOT_ID', 'GRID_ID', tabId],
      meta: {},
    },
    'CHART-1': {
      type: 'CHART',
      id: 'CHART-1',
      children: [],
      parents: ['ROOT_ID', 'GRID_ID', tabId, 'row1'],
      meta: {
        width: GRID_COLUMN_COUNT,
        height: 50,
        chartId: 100,
        sliceName: 'Existing Chart',
      },
    },
  };

  const mockDashboard = {
    id: dashboardId,
    position_json: JSON.stringify(positionJson),
  };

  const { SupersetClient } = require('@superset-ui/core');
  const originalGet = SupersetClient.get;
  const originalPut = SupersetClient.put;

  SupersetClient.get = jest.fn().mockResolvedValueOnce({
    json: { result: mockDashboard },
  });

  let putRequestBody: any = null;
  SupersetClient.put = jest.fn().mockImplementationOnce((request: any) => {
    putRequestBody = request;
    return Promise.resolve({
      json: { result: mockDashboard },
    });
  });

  const mockRowId = 'test-row-id';
  const mockNanoid = jest.spyOn(require('nanoid'), 'nanoid');
  mockNanoid.mockReturnValueOnce(mockRowId);

  try {
    await addChartToDashboard(dashboardId, chartId, tabId, sliceName);

    expect(SupersetClient.put).toHaveBeenCalled();
    const body = JSON.parse(putRequestBody.body);
    const updatedPositionJson = JSON.parse(body.position_json);

    expect(updatedPositionJson[`ROW-${mockRowId}`]).toBeDefined();
    expect(updatedPositionJson[`ROW-${mockRowId}`].type).toBe('ROW');

    expect(updatedPositionJson[tabId].children).toContain(`ROW-${mockRowId}`);

    expect(updatedPositionJson[`CHART-${chartId}`]).toBeDefined();
    expect(updatedPositionJson[`ROW-${mockRowId}`].children).toContain(
      `CHART-${chartId}`,
    );
  } finally {
    SupersetClient.get = originalGet;
    SupersetClient.put = originalPut;
    mockNanoid.mockRestore();
  }
});

test('addChartToDashboard handles empty position_json', async () => {
  const dashboardId = 123;
  const chartId = 456;
  const tabId = 'TABS_ID';
  const sliceName = 'Test Chart';

  const mockDashboard = {
    id: dashboardId,
    position_json: null,
  };

  const { SupersetClient } = require('@superset-ui/core');
  const originalGet = SupersetClient.get;
  const originalPut = SupersetClient.put;

  SupersetClient.get = jest.fn().mockResolvedValueOnce({
    json: { result: mockDashboard },
  });

  SupersetClient.put = jest.fn().mockResolvedValueOnce({
    json: { result: mockDashboard },
  });

  const mockNanoid = jest.spyOn(require('nanoid'), 'nanoid');
  mockNanoid.mockReturnValue('test-id');

  try {
    await expect(
      addChartToDashboard(dashboardId, chartId, tabId, sliceName),
    ).rejects.toThrow(`Tab ${tabId} not found in positionJson`);
  } finally {
    SupersetClient.get = originalGet;
    SupersetClient.put = originalPut;
    mockNanoid.mockRestore();
  }
});

test.each([
  {
    name: 'explicit editor',
    editors: [{ id: 1 }],
    extraEditors: [],
    canWrite: false,
  },
  {
    name: 'explicit editor',
    editors: [{ id: 1 }],
    extraEditors: [],
    canWrite: true,
  },
  { name: 'extra editor', editors: [], extraEditors: [1], canWrite: false },
  { name: 'extra editor', editors: [], extraEditors: [1], canWrite: true },
])(
  '$name overwrite requires Chart write permission ($canWrite)',
  ({ editors, extraEditors, canWrite }) => {
    const { getByRole, getByText } = setup(
      {},
      mockStore({
        ...initialState,
        explore: {
          ...initialState.explore,
          can_add: canWrite,
          can_overwrite: false,
          slice: {
            ...initialState.explore.slice,
            editors,
            extra_editors: extraEditors,
          },
        },
        user: {
          userId: 1,
          username: 'Gamma',
          roles: { Gamma: [] },
          permissions: {},
        },
      }),
    );
    const overwrite = getByRole('radio', { name: 'Save (Overwrite)' });
    if (canWrite) {
      expect(overwrite).toBeEnabled();
      expect(overwrite).toBeChecked();
    } else {
      expect(overwrite).toBeDisabled();
      expect(getByRole('radio', { name: 'Save as...' })).toBeChecked();
      expect(
        getByText('You do not have permission to edit this chart'),
      ).toBeInTheDocument();
    }
  },
);

const PROHIBITED =
  'Auto-refresh isn\'t allowed on this dashboard. Set refresh frequency to "Don\'t refresh".';

const saveChartToDashboardTab = async (putResponse: Response) => {
  const dashboardId = 10;
  fetchMock.removeRoutes();
  fetchMock.get(`glob:*/api/v1/dashboard/${dashboardId}/tabs`, {
    result: {
      tab_tree: [
        { value: 'TAB-1', title: 'Tab 1', parents: ['ROOT_ID'], children: [] },
      ],
    },
  });
  fetchMock.get(`glob:*/api/v1/dashboard/${dashboardId}`, {
    result: {
      id: dashboardId,
      dashboard_title: 'Sales',
      owners: [{ id: 1 }],
      position_json: JSON.stringify({
        'TAB-1': { type: 'TAB', id: 'TAB-1', children: [] },
      }),
    },
  });
  fetchMock.put(`glob:*/api/v1/dashboard/${dashboardId}`, putResponse);
  const addDangerToast = jest.fn();
  const createSlice = jest.fn().mockResolvedValue({ id: 1 });
  const store = mockStore({
    ...initialState,
    explore: {
      ...initialState.explore,
      datasource: { type: 'table' },
      slice: null,
    },
    user: {
      userId: 1,
      username: 'admin',
      permissions: {},
      roles: { Admin: [['can_write', 'Dashboard']] },
    },
  });
  const { getByRole, getByTestId } = setup(
    {
      ...defaultProps,
      addDangerToast,
      dashboardId,
      actions: {
        createSlice,
        setFormData: jest.fn(),
        saveSliceFailed: jest.fn(),
      },
    },
    store,
  );
  await waitFor(() => expect(getByTestId('mock-tree-select')).toBeEnabled());
  fireEvent.change(getByTestId('new-chart-name'), {
    target: { value: 'New chart' },
  });
  fireEvent.click(getByRole('button', { name: 'Save' }));
  await waitFor(() => expect(addDangerToast).toHaveBeenCalled());
  expect(createSlice).toHaveBeenCalled();
  return addDangerToast;
};

test('adding a saved chart to a tab says the chart was saved and shows the server refusal reason', async () => {
  const addDangerToast = await saveChartToDashboardTab(
    new Response(
      JSON.stringify({
        errors: [
          {
            code: 'auto_refresh_prohibited',
            field: 'json_metadata.refresh_frequency',
            message: PROHIBITED,
          },
        ],
        message: { 'json_metadata.refresh_frequency': [PROHIBITED] },
      }),
      { status: 422, statusText: 'UNPROCESSABLE ENTITY' },
    ),
  );

  expect(addDangerToast).toHaveBeenCalledTimes(1);
  expect(addDangerToast).toHaveBeenCalledWith(
    `Chart was saved but could not be added to the selected tab. ${PROHIBITED}`,
  );
});

test('adding a saved chart to a tab keeps the generic toast on a server error', async () => {
  const addDangerToast = await saveChartToDashboardTab(
    new Response(JSON.stringify({ message: 'Fatal error' }), {
      status: 500,
      statusText: 'INTERNAL SERVER ERROR',
    }),
  );

  expect(addDangerToast).toHaveBeenCalledWith(
    'Chart was saved but could not be added to the selected tab.',
  );
  await new Promise(resolve => setTimeout(resolve, 0));
  expect(addDangerToast).toHaveBeenCalledTimes(1);
});

test.each([
  ['Save (Overwrite)', 7],
  ['Save as...', 7],
  ['Save (Overwrite)', null],
  ['Save as...', null],
] as const)(
  '%s saves report context only with source dashboard %s',
  async (mode, dashboardId) => {
    sessionStorage.clear();
    let formData = {} as QueryFormData;
    const getState = () => ({ explore: { form_data: formData } });
    fetchMock.put('glob:*/api/v1/chart/1', { id: 1, result: {} });
    fetchMock.post('glob:*/api/v1/chart/', { id: 2, result: {} });
    const { getByRole, getByTestId } = setup(
      {
        ...defaultProps,
        dashboardId,
        sliceName: 'Source chart',
        actions: {
          setFormData: (data: QueryFormData) => {
            formData = data;
          },
          updateSlice: (
            ...args: Parameters<typeof saveModalActions.updateSlice>
          ) => saveModalActions.updateSlice(...args)(jest.fn(), getState),
          createSlice: (
            ...args: Parameters<typeof saveModalActions.createSlice>
          ) => saveModalActions.createSlice(...args)(jest.fn(), getState),
          getSliceDashboards: jest.fn().mockResolvedValue([8]),
          saveSliceFailed: jest.fn(),
        },
      },
      mockStore({
        ...initialState,
        explore: { ...initialState.explore, datasource: { type: 'table' } },
      }),
    );
    fireEvent.click(getByRole('radio', { name: mode }));
    if (mode === 'Save as...') {
      fireEvent.change(getByTestId('new-chart-name'), {
        target: { value: 'Dashboard context copy' },
      });
    }
    fireEvent.click(getByRole('button', { name: 'Save' }));
    const endpoint =
      mode === 'Save as...' ? 'glob:*/api/v1/chart/' : 'glob:*/api/v1/chart/1';
    await waitFor(() =>
      expect(fetchMock.callHistory.calls(endpoint)).toHaveLength(1),
    );
    const payload = JSON.parse(
      String(fetchMock.callHistory.calls(endpoint)[0].options.body),
    );
    expect(JSON.parse(payload.params)).not.toHaveProperty('dashboardId');
    const context = JSON.parse(payload.query_context);
    expect(context.form_data.dashboardId).toBe(dashboardId ?? undefined);
  },
);

test('reopening a saved report context without a dashboard does not select or add its source', async () => {
  sessionStorage.clear();
  window.history.pushState({}, '', '/explore/?slice_id=1');
  const saved = await saveModalActions.getSlicePayload(
    'Copy on another dashboard',
    { ...exploreInitialData.form_data, dashboardId: 7 },
    [8],
    [],
  );
  const persisted = JSON.parse(saved.params ?? '{}') as QueryFormData;
  const dispatch = jest.fn();
  hydrateExplore({ ...exploreInitialData, form_data: persisted })(
    dispatch,
    () =>
      ({
        user: {},
        charts: {},
        datasources: {},
        common: { conf: {} },
        explore: {},
      }) as ExplorePageState,
  );
  const hydrated = dispatch.mock.calls[0][0].data.explore;
  let formData = persisted;
  fetchMock.put('glob:*/api/v1/chart/1', { id: 1, result: {} });
  const { getByRole, getByTestId } = setup(
    {
      ...defaultProps,
      sliceName: 'Copy on another dashboard',
      form_data: hydrated.form_data,
      dashboardId: hydrated.form_data.dashboardId ?? null,
      actions: {
        setFormData: (data: QueryFormData) => {
          formData = data;
        },
        getSliceDashboards: jest.fn().mockResolvedValue([8]),
        updateSlice: (
          ...args: Parameters<typeof saveModalActions.updateSlice>
        ) =>
          saveModalActions.updateSlice(...args)(jest.fn(), () => ({
            explore: { form_data: formData },
          })),
        saveSliceFailed: jest.fn(),
      },
    },
    mockStore({
      ...initialState,
      explore: { ...initialState.explore, datasource: { type: 'table' } },
    }),
  );
  expect(getByTestId('mock-async-select')).toHaveValue('');
  expect(hydrated.form_data).not.toHaveProperty('dashboardId');
  fireEvent.click(getByRole('button', { name: 'Save' }));
  await waitFor(() =>
    expect(fetchMock.callHistory.calls('glob:*/api/v1/chart/1')).toHaveLength(
      1,
    ),
  );
  const payload = JSON.parse(
    String(
      fetchMock.callHistory.calls('glob:*/api/v1/chart/1')[0].options.body,
    ),
  );
  expect(payload.dashboards).toEqual([8]);
  expect(JSON.parse(payload.params)).not.toHaveProperty('dashboardId');
  expect(JSON.parse(payload.query_context).form_data).not.toHaveProperty(
    'dashboardId',
  );
  expect(fetchMock.callHistory.calls('glob:*/api/v1/dashboard/7')).toHaveLength(
    0,
  );
});
