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
import {
  createStore,
  render,
  screen,
  userEvent,
  waitFor,
} from 'spec/helpers/testing-library';
import reducerIndex from 'spec/helpers/reducerIndex';
import { FilterBarOrientation, type RootState } from 'src/dashboard/types';
import { DASHBOARD_HEADER_ID } from 'src/dashboard/util/constants';
import type { SavedView, SavedViewsState } from './types';
import SavedViewsControl from './SavedViewsControl';
import SavedViewBanners from './SavedViewBanners';

const DASHBOARD_ID = 7;
const REGION = 'NATIVE_FILTER-region';
const QUARTER = 'NATIVE_FILTER-quarter';
const LIST_URL = `glob:*/api/v1/dashboard/${DASHBOARD_ID}/saved_views/`;

const apac: SavedView = {
  id: '11111111-1111-1111-1111-111111111111',
  name: 'APAC weekly',
  is_default: true,
  data_mask: {
    [REGION]: {
      filterState: { value: ['APAC'] },
      extraFormData: { filters: [{ col: 'region', op: 'IN', val: ['APAC'] }] },
    },
  },
  filter_names: { [REGION]: 'Region' },
  changed_on: null,
};

const filters = {
  [REGION]: {
    id: REGION,
    name: 'Region',
    type: 'NATIVE_FILTER',
    filterType: 'filter_select',
    controlValues: {},
    targets: [],
    defaultDataMask: {},
  },
  [QUARTER]: {
    id: QUARTER,
    name: 'Quarter',
    type: 'NATIVE_FILTER',
    filterType: 'filter_select',
    controlValues: {},
    targets: [],
    defaultDataMask: { filterState: { value: ['Q4'] } },
  },
};

const mask = (id: string, value: unknown) => ({
  id,
  filterState: { value },
  extraFormData: {},
  ownState: {},
});

const stateWith = ({
  dataMask = { [REGION]: mask(REGION, null), [QUARTER]: mask(QUARTER, ['Q4']) },
  savedViews = {},
}: {
  dataMask?: Record<string, unknown>;
  savedViews?: Record<string, unknown>;
} = {}) => ({
  user: {
    userId: 1,
    roles: {
      Viewer: [
        ['can_read', 'DashboardSavedView'],
        ['can_write', 'DashboardSavedView'],
      ],
    },
  },
  dashboardInfo: { id: DASHBOARD_ID },
  dashboardLayout: {
    present: { [DASHBOARD_HEADER_ID]: { meta: { text: 'Sales Pipeline' } } },
    past: [],
    future: [],
  },
  nativeFilters: { filters },
  dataMask,
  dashboardSavedViews: {
    dashboardId: DASHBOARD_ID,
    loaded: true,
    views: [apac],
    maxCount: 25,
    activeViewId: null,
    openedWithDefault: false,
    partialApply: null,
    ...savedViews,
  },
});

const renderWithStore = (
  ui: JSX.Element,
  initialState: ReturnType<typeof stateWith>,
) => {
  const store = createStore(initialState, reducerIndex);
  const getState = () =>
    store.getState() as unknown as RootState & {
      dashboardSavedViews: SavedViewsState;
    };
  return { ...render(ui, { useRedux: true, store }), store: { getState } };
};

const renderControl = (
  orientation = FilterBarOrientation.Vertical,
  initialState = stateWith(),
) =>
  renderWithStore(
    <SavedViewsControl orientation={orientation} />,
    initialState,
  );

beforeEach(() => {
  window.featureFlags = { DASHBOARD_SAVED_VIEWS: true };
  fetchMock.get(LIST_URL, { result: [apac], count: 1, max_count: 25 });
});

afterEach(() => {
  window.featureFlags = {};
  fetchMock.clearHistory().removeRoutes();
});

test('is hidden with a BigInt filter when the feature flag is off', () => {
  window.featureFlags = {};
  renderControl(
    FilterBarOrientation.Vertical,
    stateWith({ dataMask: { [REGION]: mask(REGION, [9007199254740993n]) } }),
  );
  expect(screen.queryByTestId('saved-views-trigger')).not.toBeInTheDocument();
});

test('is hidden for users without an account', () => {
  render(<SavedViewsControl orientation={FilterBarOrientation.Vertical} />, {
    useRedux: true,
    initialState: { ...stateWith(), user: {} },
  });
  expect(screen.queryByTestId('saved-views-trigger')).not.toBeInTheDocument();
});

test('shows the dashboard default and the user views', async () => {
  renderControl();
  expect(screen.getByText('View')).toBeInTheDocument();
  expect(screen.getByTestId('saved-views-trigger')).toHaveTextContent(
    'Dashboard default',
  );
  expect(screen.queryByTestId('saved-views-changed')).not.toBeInTheDocument();

  await userEvent.click(screen.getByTestId('saved-views-trigger'));
  expect(await screen.findByText('My views')).toBeInTheDocument();
  expect(screen.getByText('APAC weekly')).toBeInTheDocument();
  expect(screen.getByText('Region: APAC')).toBeInTheDocument();
  expect(
    screen.getByText('Save current filters as a view…'),
  ).toBeInTheDocument();
  expect(screen.getByText('Manage my views')).toBeInTheDocument();
});

test('selecting a view applies its resolved filters at once', async () => {
  // Picking a view is an explicit apply, so it asks for missing values to be re-read.
  const resolvedUrl = `glob:*/api/v1/dashboard/${DASHBOARD_ID}/saved_views/${apac.id}/resolved?refresh=true`;
  fetchMock.get(resolvedUrl, {
    result: { view: apac, data_mask: apac.data_mask, skipped: [] },
  });
  const { store } = renderControl();

  await userEvent.click(screen.getByTestId('saved-views-trigger'));
  await userEvent.click(await screen.findByText('APAC weekly'));

  await waitFor(() =>
    expect(store.getState().dashboardSavedViews.activeViewId).toBe(apac.id),
  );
  const { dataMask } = store.getState();
  expect(dataMask[REGION].filterState?.value).toEqual(['APAC']);
  // Filters the view doesn't cover go back to the dashboard default.
  expect(dataMask[QUARTER].filterState?.value).toEqual(['Q4']);
  expect(fetchMock.callHistory.calls(resolvedUrl)).toHaveLength(1);
});

test('changed filters show a dot and a save link', async () => {
  renderControl(
    FilterBarOrientation.Vertical,
    stateWith({
      dataMask: {
        [REGION]: mask(REGION, ['EMEA']),
        [QUARTER]: mask(QUARTER, ['Q4']),
      },
    }),
  );
  expect(screen.getByTestId('saved-views-changed')).toHaveTextContent(
    'Filters changed · Save view',
  );
  expect(screen.getAllByLabelText('Filters changed').length).toBeGreaterThan(0);
});

test('saving stores the applied native filter selections', async () => {
  const createdView: SavedView = {
    ...apac,
    id: '22222222-2222-2222-2222-222222222222',
    name: 'EMEA',
    is_default: false,
  };
  fetchMock.post(LIST_URL, { result: createdView });
  const { store } = renderControl(
    FilterBarOrientation.Vertical,
    stateWith({
      dataMask: {
        [REGION]: mask(REGION, ['EMEA']),
        [QUARTER]: mask(QUARTER, ['Q4']),
        CROSS_FILTER: { id: 'CROSS_FILTER', filterState: { value: 'x' } },
      },
    }),
  );

  await userEvent.click(screen.getByText('Save view'));
  expect(await screen.findByTestId('saved-view-summary')).toHaveTextContent(
    'Saves: Region: EMEA · Quarter: Q4',
  );
  await userEvent.type(screen.getByTestId('saved-view-name-input'), 'EMEA');
  await userEvent.click(screen.getByTestId('saved-view-default-checkbox'));
  await userEvent.click(screen.getByRole('button', { name: 'Save' }));

  await waitFor(() =>
    expect(store.getState().dashboardSavedViews.activeViewId).toBe(
      createdView.id,
    ),
  );
  const body = JSON.parse(
    fetchMock.callHistory.lastCall(LIST_URL)?.options?.body as string,
  );
  expect(body.name).toBe('EMEA');
  expect(body.is_default).toBe(true);
  expect(Object.keys(body.data_mask)).toEqual([REGION, QUARTER]);
  expect(body.data_mask[REGION].filterState.value).toEqual(['EMEA']);
});

test('the save dialog refuses a name already in use', async () => {
  renderControl(
    FilterBarOrientation.Vertical,
    stateWith({
      dataMask: {
        [REGION]: mask(REGION, ['EMEA']),
        [QUARTER]: mask(QUARTER, ['Q4']),
      },
    }),
  );
  await userEvent.click(screen.getByText('Save view'));
  await userEvent.type(
    await screen.findByTestId('saved-view-name-input'),
    'apac WEEKLY',
  );
  expect(
    screen.getByText('You already have a view with this name.'),
  ).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
});

test('the save dialog trims a name like the server before comparing', async () => {
  renderControl(
    FilterBarOrientation.Vertical,
    stateWith({
      dataMask: {
        [REGION]: mask(REGION, ['EMEA']),
        [QUARTER]: mask(QUARTER, ['Q4']),
      },
    }),
  );
  await userEvent.click(screen.getByText('Save view'));
  // Python's str.strip() removes U+0085, so the server sees "APAC weekly".
  await userEvent.type(
    await screen.findByTestId('saved-view-name-input'),
    'APAC weekly\u0085',
  );
  expect(
    screen.getByText('You already have a view with this name.'),
  ).toBeInTheDocument();
  expect(screen.getByRole('button', { name: 'Save' })).toBeDisabled();
});

test('on a changed saved view the menu offers update and save as new', async () => {
  const putUrl = `glob:*/api/v1/dashboard/${DASHBOARD_ID}/saved_views/${apac.id}`;
  fetchMock.put(putUrl, { result: apac });
  renderControl(
    FilterBarOrientation.Vertical,
    stateWith({
      dataMask: {
        [REGION]: mask(REGION, ['EMEA']),
        [QUARTER]: mask(QUARTER, ['Q4']),
      },
      savedViews: { activeViewId: apac.id },
    }),
  );
  await userEvent.click(screen.getByTestId('saved-views-trigger'));
  expect(await screen.findByText('Save as new view…')).toBeInTheDocument();
  await userEvent.click(screen.getByText('Update "APAC weekly"'));
  await waitFor(() =>
    expect(fetchMock.callHistory.calls(putUrl)).toHaveLength(1),
  );
  const body = JSON.parse(
    fetchMock.callHistory.lastCall(putUrl)?.options?.body as string,
  );
  expect(body.data_mask[REGION].filterState.value).toEqual(['EMEA']);
});

test('horizontal bar shows a menu button, or the selected view name', () => {
  const { unmount } = renderControl(FilterBarOrientation.Horizontal);
  expect(screen.getByLabelText('Saved views')).toBeInTheDocument();
  unmount();

  renderControl(
    FilterBarOrientation.Horizontal,
    stateWith({
      dataMask: {
        [REGION]: { id: REGION, ...apac.data_mask[REGION] },
        [QUARTER]: mask(QUARTER, ['Q4']),
      },
      savedViews: { activeViewId: apac.id },
    }),
  );
  expect(screen.getByTestId('saved-views-trigger')).toHaveTextContent(
    'APAC weekly',
  );
  expect(screen.queryByLabelText('Filters changed')).not.toBeInTheDocument();
});

test('manage my views toggles the default and deletes a view', async () => {
  const viewUrl = `glob:*/api/v1/dashboard/${DASHBOARD_ID}/saved_views/${apac.id}`;
  fetchMock.put(viewUrl, { result: { ...apac, is_default: false } });
  fetchMock.delete(viewUrl, { message: 'OK' });
  const { store } = renderControl();

  await userEvent.click(screen.getByTestId('saved-views-trigger'));
  await userEvent.click(await screen.findByText('Manage my views'));
  expect(
    await screen.findByText('My views on Sales Pipeline'),
  ).toBeInTheDocument();

  await userEvent.click(screen.getByTestId('saved-view-default-toggle'));
  await waitFor(() =>
    expect(store.getState().dashboardSavedViews.views[0].is_default).toBe(
      false,
    ),
  );
  expect(
    JSON.parse(
      fetchMock.callHistory.lastCall(viewUrl)?.options?.body as string,
    ),
  ).toEqual({ is_default: false });

  await userEvent.click(screen.getByRole('button', { name: 'Delete' }));
  expect(
    await screen.findByText('Delete the view "APAC weekly"?'),
  ).toBeInTheDocument();
  const deleteButtons = screen.getAllByRole('button', { name: 'Delete' });
  await userEvent.click(deleteButtons[deleteButtons.length - 1]);
  await waitFor(() =>
    expect(store.getState().dashboardSavedViews.views).toHaveLength(0),
  );
});

test('the partial apply warning names what was skipped', async () => {
  const putUrl = `glob:*/api/v1/dashboard/${DASHBOARD_ID}/saved_views/${apac.id}`;
  fetchMock.put(putUrl, { result: apac });
  const { store } = renderWithStore(
    <SavedViewBanners />,
    stateWith({
      savedViews: {
        activeViewId: apac.id,
        partialApply: {
          viewId: apac.id,
          viewName: 'APAC weekly',
          skipped: [
            {
              filter_id: 'NATIVE_FILTER-line',
              filter_name: 'Product line',
              reason: 'filter_removed',
              values: [],
            },
            {
              filter_id: REGION,
              filter_name: 'Region',
              reason: 'values_missing',
              values: ['Atlantis'],
            },
          ],
        },
      },
    }),
  );

  const banner = screen.getByTestId('saved-view-partial-apply');
  expect(banner).toHaveTextContent(
    'Product line was removed from this dashboard after you saved “APAC weekly”.',
  );
  expect(banner).toHaveTextContent('Region “Atlantis” no longer exists.');
  expect(banner).toHaveTextContent('The rest of the view was applied.');

  await userEvent.click(screen.getByRole('button', { name: 'Update view' }));
  await waitFor(() =>
    expect(store.getState().dashboardSavedViews.partialApply).toBeNull(),
  );
});

test('the default view bar offers the dashboard default', async () => {
  const { store } = renderWithStore(
    <SavedViewBanners />,
    stateWith({
      dataMask: {
        [REGION]: mask(REGION, ['APAC']),
        [QUARTER]: mask(QUARTER, ['Q1']),
      },
      savedViews: { activeViewId: apac.id, openedWithDefault: true },
    }),
  );

  expect(screen.getByTestId('saved-view-default-banner')).toHaveTextContent(
    'Showing your default view APAC weekly · Show dashboard default',
  );
  await userEvent.click(
    screen.getByRole('button', { name: 'Show dashboard default' }),
  );

  await waitFor(() =>
    expect(store.getState().dashboardSavedViews.activeViewId).toBeNull(),
  );
  expect(store.getState().dataMask[QUARTER].filterState?.value).toEqual(['Q4']);
  expect(
    screen.queryByTestId('saved-view-default-banner'),
  ).not.toBeInTheDocument();
});

test('a partially applied view is not marked as changed', async () => {
  // Picking a view is an explicit apply, so it asks for missing values to be re-read.
  const resolvedUrl = `glob:*/api/v1/dashboard/${DASHBOARD_ID}/saved_views/${apac.id}/resolved?refresh=true`;
  const stored: SavedView = {
    ...apac,
    data_mask: {
      [REGION]: { filterState: { value: ['APAC', 'Oceania'] } },
    },
  };
  fetchMock.get(resolvedUrl, {
    result: {
      view: stored,
      data_mask: { [REGION]: { filterState: { value: ['APAC'] } } },
      skipped: [
        {
          filter_id: REGION,
          filter_name: 'Region',
          reason: 'values_missing',
          values: ['Oceania'],
        },
      ],
    },
  });
  const { store } = renderControl(
    FilterBarOrientation.Vertical,
    stateWith({ savedViews: { views: [stored] } }),
  );

  await userEvent.click(screen.getByTestId('saved-views-trigger'));
  await userEvent.click(await screen.findByText('APAC weekly'));

  await waitFor(() =>
    expect(store.getState().dashboardSavedViews.partialApply?.viewId).toBe(
      apac.id,
    ),
  );
  expect(screen.queryByTestId('saved-views-changed')).not.toBeInTheDocument();
});

test.each(['can_read', 'can_write'])(
  'is hidden without the saved-view %s permission',
  missing => {
    render(<SavedViewsControl orientation={FilterBarOrientation.Vertical} />, {
      useRedux: true,
      initialState: {
        ...stateWith(),
        user: {
          userId: 1,
          roles: {
            Viewer: [
              ['can_read', 'Dashboard'],
              ...['can_read', 'can_write']
                .filter(permission => permission !== missing)
                .map(permission => [permission, 'DashboardSavedView']),
            ],
          },
        },
      },
    });
    expect(screen.queryByTestId('saved-views-trigger')).not.toBeInTheDocument();
    expect(fetchMock.callHistory.calls()).toHaveLength(0);
  },
);

test.each<[FilterBarOrientation, 'save' | 'manage']>([
  [FilterBarOrientation.Vertical, 'save'],
  [FilterBarOrientation.Horizontal, 'save'],
  [FilterBarOrientation.Vertical, 'manage'],
  [FilterBarOrientation.Horizontal, 'manage'],
])(
  'returns focus to the %s picker after closing the %s dialog',
  async (orientation, dialog) => {
    renderControl(orientation);
    const trigger = screen.getByTestId('saved-views-trigger');
    await userEvent.click(trigger);
    await userEvent.click(
      await screen.findByText(
        dialog === 'save'
          ? 'Save current filters as a view…'
          : 'Manage my views',
      ),
    );
    expect(await screen.findByRole('dialog')).toBeInTheDocument();
    if (dialog === 'save') {
      await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
    } else {
      await userEvent.click(screen.getByRole('button', { name: 'Done' }));
    }
    await waitFor(() => expect(trigger).toHaveFocus());
  },
);

test.each([FilterBarOrientation.Vertical, FilterBarOrientation.Horizontal])(
  'returns focus to the %s picker after saving a new view',
  async orientation => {
    fetchMock.post(LIST_URL, {
      result: { ...apac, name: 'Another selection' },
    });
    renderControl(orientation);
    await userEvent.click(screen.getByTestId('saved-views-trigger'));
    await userEvent.click(
      await screen.findByText('Save current filters as a view…'),
    );
    await userEvent.type(
      await screen.findByTestId('saved-view-name-input'),
      'Another selection',
    );
    await userEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => {
      expect(screen.getByTestId('saved-views-trigger')).toHaveTextContent(
        'Another selection',
      );
      expect(screen.getByTestId('saved-views-trigger')).toHaveFocus();
    });
  },
);
