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

import {
  AnyAction,
  combineReducers,
  createStore,
  applyMiddleware,
  compose,
} from 'redux';
import { Provider } from 'react-redux';
import thunk, { ThunkDispatch } from 'redux-thunk';
import { ActionCreators } from 'redux-undo';
import mockState from 'spec/fixtures/mockState';
import reducerIndex from 'spec/helpers/reducerIndex';
import { sliceId as chartId } from 'spec/fixtures/mockChartQueries';
import {
  screen,
  render,
  waitFor,
  fireEvent,
  userEvent,
  act,
} from 'spec/helpers/testing-library';
import { createSelectNativeFilter } from 'spec/fixtures/mockNativeFilters';
import { updateDataMask } from 'src/dataMask/actions';
import { updateComponents } from 'src/dashboard/actions/dashboardLayout';
import type {
  LayoutItem,
  LayoutItemMeta,
  RootState,
} from 'src/dashboard/types';
import { nativeFiltersInfo } from 'src/dashboard/fixtures/mockNativeFilters';
import newComponentFactory from 'src/dashboard/util/newComponentFactory';
import { initialState } from 'src/SqlLab/fixtures';
import {
  SET_DIRECT_PATH,
  setEditMode,
} from 'src/dashboard/actions/dashboardState';
import {
  enableMobileConsumptionFlag,
  mockMobileMatchMedia,
} from 'spec/helpers/mobileTestUtils';
import {
  CHART_TYPE,
  COLUMN_TYPE,
  ROW_TYPE,
} from '../../../util/componentTypes';
import ChartHolder, { CHART_MARGIN, MOBILE_CHROME_HEIGHT } from './ChartHolder';
import {
  GRID_BASE_UNIT,
  GRID_GUTTER_SIZE,
  GRID_MIN_ROW_UNITS,
} from '../../../util/constants';

const DEFAULT_HEADER_HEIGHT = 22;

let scrollViewBase: any;

const defaultProps = {
  component: {
    ...newComponentFactory(CHART_TYPE),
    id: 'CHART-ID',
    parents: ['ROOT_ID', 'TABS_ID', 'TAB_ID', 'ROW_ID'],
    meta: {
      uuid: `CHART-${chartId}`,
      chartId,
      width: 3,
      height: 10,
      chartName: 'Mock chart name',
    },
  },
  parentComponent: {
    ...newComponentFactory(ROW_TYPE),
    id: 'ROW_ID',
    children: ['COLUMN_ID'],
  },
  index: 0,
  depth: 0,
  id: 'CHART-ID',
  parentId: 'ROW_ID',
  availableColumnCount: 12,
  columnWidth: 300,
  onResizeStart: () => {},
  onResize: () => {},
  onResizeStop: () => {},
  handleComponentDrop: () => {},
  deleteComponent: () => {},
  updateComponents: () => {},
  editMode: false,
  isComponentVisible: true,
  dashboardId: 123,
  nativeFilters: nativeFiltersInfo.filters,
  fullSizeChartId: chartId,
  setFullSizeChartId: () => {},
};

beforeAll(() => {
  scrollViewBase = window.HTMLElement.prototype.scrollIntoView;
  window.HTMLElement.prototype.scrollIntoView = () => {};
});

afterAll(() => {
  window.HTMLElement.prototype.scrollIntoView = scrollViewBase;
});

const createMockStore = (customState: any = {}) =>
  createStore(
    combineReducers(reducerIndex),
    { ...mockState, ...(initialState as any), ...customState },
    compose(applyMiddleware(thunk)),
  );

const renderWrapper = (store = createMockStore(), props: any = {}) =>
  render(<ChartHolder {...defaultProps} {...props} />, {
    useRouter: true,
    useDnd: true,
    useRedux: true,
    store,
  });

test('updates display titles from applied filters and preserves the editable base title', async () => {
  const filter = createSelectNativeFilter('country-filter', 'Country');
  const store = createMockStore({
    dashboardInfo: {
      ...mockState.dashboardInfo,
      metadata: { native_filter_configuration: [filter] },
    },
    dashboardLayout: {
      ...mockState.dashboardLayout,
      present: {
        ...mockState.dashboardLayout.present,
        'CHART-ID': defaultProps.component,
      },
    },
    dataMask: {
      [filter.id]: { id: filter.id, filterState: { value: ['Brazil'] } },
    },
  });
  const component = {
    ...defaultProps.component,
    meta: {
      ...defaultProps.component.meta,
      sliceName: 'Revenue',
      dynamicTitle: {
        template: '{{chart_title}} in {{country}}',
        tokenMappings: { country: filter.id },
      },
    },
  };
  const { rerender } = renderWrapper(store, { component, isInView: true });
  expect(screen.getByText('Revenue in Brazil')).toBeVisible();
  act(() =>
    store.dispatch(
      updateDataMask(filter.id, { filterState: { value: ['Portugal'] } }),
    ),
  );
  expect(screen.getByText('Revenue in Portugal')).toBeVisible();
  rerender(
    <Provider store={store}>
      <ChartHolder {...defaultProps} component={component} editMode isInView />
    </Provider>,
  );
  expect(screen.getByText('Revenue', { exact: true })).toBeVisible();
  expect(
    screen.getByRole('button', { name: 'Configure chart title' }),
  ).toBeInTheDocument();
  rerender(
    <Provider store={store}>
      <ChartHolder
        {...defaultProps}
        component={component}
        editMode={false}
        isInView
      />
    </Provider>,
  );
  expect(
    screen.getByText('Revenue in Portugal', { exact: true }),
  ).toBeVisible();
  act(() =>
    store.dispatch(updateDataMask(filter.id, { filterState: { value: [] } })),
  );
  expect(screen.getByText('Revenue', { exact: true })).toBeVisible();
});

test('applies a local title draft through the existing unsaved layout and undo history', async () => {
  const store = createMockStore({
    dashboardState: { ...mockState.dashboardState, hasUnsavedChanges: false },
    dashboardLayout: {
      past: [],
      future: [],
      present: {
        ...mockState.dashboardLayout.present,
        'CHART-ID': defaultProps.component,
      },
    },
  });
  const dispatch = store.dispatch as ThunkDispatch<
    RootState,
    undefined,
    AnyAction
  >;
  renderWrapper(store, {
    editMode: true,
    updateComponents: (components: Parameters<typeof updateComponents>[0]) =>
      dispatch(updateComponents(components)),
  });
  await userEvent.click(
    screen.getByRole('button', { name: 'Configure chart title' }),
  );
  fireEvent.change(screen.getByLabelText('Base title'), {
    target: { value: 'Revenue' },
  });
  await userEvent.click(
    screen.getByRole('checkbox', { name: 'Use a dynamic title' }),
  );
  fireEvent.change(screen.getByLabelText('Title template'), {
    target: { value: '{{chart_title}} overview' },
  });
  await userEvent.click(screen.getByRole('button', { name: 'Apply' }));
  const changed = store.getState().dashboardLayout.present['CHART-ID'];
  expect(changed.meta).toMatchObject({
    ...defaultProps.component.meta,
    sliceNameOverride: 'Revenue',
    dynamicTitle: { template: '{{chart_title}} overview', tokenMappings: {} },
  });
  expect(store.getState().dashboardState.hasUnsavedChanges).toBe(true);
  act(() => store.dispatch(ActionCreators.undo()));
  expect(store.getState().dashboardLayout.present['CHART-ID']).toEqual(
    defaultProps.component,
  );
  act(() => store.dispatch(ActionCreators.redo()));
  expect(store.getState().dashboardLayout.present['CHART-ID']).toEqual(changed);
  expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
});

const renderEditableTitle = (meta: Partial<LayoutItemMeta> = {}) => {
  const component = {
    ...defaultProps.component,
    meta: { ...defaultProps.component.meta, sliceName: 'Revenue', ...meta },
  };
  const store = createMockStore({
    dashboardState: { ...mockState.dashboardState, hasUnsavedChanges: false },
    dashboardLayout: {
      past: [],
      future: [],
      present: { 'CHART-ID': component },
    },
  });
  const dispatch = store.dispatch as ThunkDispatch<
    RootState,
    undefined,
    AnyAction
  >;
  const update = jest.fn((components: Parameters<typeof updateComponents>[0]) =>
    dispatch(updateComponents(components)),
  );
  const { rerender } = renderWrapper(store, {
    component,
    editMode: true,
    isInView: true,
    updateComponents: update,
  });
  const rerenderChart = (nextComponent: LayoutItem, editMode = false) =>
    rerender(
      <Provider store={store}>
        <ChartHolder
          {...defaultProps}
          component={nextComponent}
          editMode={editMode}
          isInView
          updateComponents={update}
        />
      </Provider>,
    );
  return { component, store, update, rerenderChart };
};

test.each<{
  name: string;
  override: Partial<LayoutItemMeta>;
  action: 'enable' | 'template' | 'unchanged' | 'disable' | 'restore';
}>([
  { name: 'absent override when enabling', override: {}, action: 'enable' },
  {
    name: 'undefined override when editing the template',
    override: { sliceNameOverride: undefined },
    action: 'template',
  },
  {
    name: 'empty override when editing the template',
    override: { sliceNameOverride: '' },
    action: 'template',
  },
  {
    name: 'explicit override when editing the template',
    override: { sliceNameOverride: 'Local revenue' },
    action: 'template',
  },
  {
    name: 'explicit override equal to the original name',
    override: { sliceNameOverride: 'Revenue' },
    action: 'template',
  },
  {
    name: 'absent override with unchanged Apply',
    override: {},
    action: 'unchanged',
  },
  {
    name: 'empty override with unchanged Apply',
    override: { sliceNameOverride: '' },
    action: 'unchanged',
  },
  { name: 'absent override when disabling', override: {}, action: 'disable' },
  {
    name: 'explicit override when disabling',
    override: { sliceNameOverride: 'Local revenue' },
    action: 'disable',
  },
  {
    name: 'absent override after editing and restoring the base',
    override: {},
    action: 'restore',
  },
])(
  'preserves $name through save, reload, and chart rename',
  async ({ override, action }) => {
    const config = {
      template: '{{chart_title}} overview',
      tokenMappings: {},
    };
    const { component, store, rerenderChart } = renderEditableTitle({
      ...override,
      ...(action === 'enable' ? {} : { dynamicTitle: config }),
    });
    await userEvent.click(
      screen.getByRole('button', { name: 'Configure chart title' }),
    );
    if (action === 'enable' || action === 'disable') {
      await userEvent.click(
        screen.getByRole('checkbox', { name: 'Use a dynamic title' }),
      );
    }
    if (action === 'enable' || action === 'template') {
      fireEvent.change(screen.getByLabelText('Title template'), {
        target: { value: '{{chart_title}} summary' },
      });
    }
    if (action === 'restore') {
      fireEvent.change(screen.getByLabelText('Base title'), {
        target: { value: 'Temporary name' },
      });
      fireEvent.change(screen.getByLabelText('Base title'), {
        target: { value: 'Revenue' },
      });
    }
    await userEvent.click(screen.getByRole('button', { name: 'Apply' }));
    const saved = store.getState().dashboardLayout.present['CHART-ID'];
    expect(Object.hasOwn(saved.meta, 'sliceNameOverride')).toBe(
      Object.hasOwn(component.meta, 'sliceNameOverride'),
    );
    expect(saved.meta.sliceNameOverride).toBe(override.sliceNameOverride);
    expect(saved.meta.sliceName).toBe('Revenue');
    expect(saved.meta.dynamicTitle).toEqual(
      action === 'disable'
        ? undefined
        : {
            ...config,
            template:
              action === 'enable' || action === 'template'
                ? '{{chart_title}} summary'
                : config.template,
          },
    );

    // A dashboard reload syncs sliceName from the renamed saved chart.
    const reloaded: LayoutItem = JSON.parse(JSON.stringify(saved));
    reloaded.meta.sliceName = 'Net revenue';
    rerenderChart(reloaded);
    const expectedBase = override.sliceNameOverride || 'Net revenue';
    const expectedTitle =
      action === 'disable'
        ? expectedBase
        : `${expectedBase} ${action === 'enable' || action === 'template' ? 'summary' : 'overview'}`;
    expect(screen.getByText(expectedTitle, { exact: true })).toBeVisible();
    rerenderChart(reloaded, true);
    expect(screen.getByText(expectedBase, { exact: true })).toBeVisible();
    await userEvent.click(
      screen.getByRole('button', { name: 'Configure chart title' }),
    );
    await userEvent.click(screen.getByRole('button', { name: 'Apply' }));
    expect(
      store.getState().dashboardLayout.present['CHART-ID'].meta
        .sliceNameOverride,
    ).toBe(override.sliceNameOverride);
  },
);

test('clearing an existing override keeps inheritance after reopening and applying', async () => {
  const { store, rerenderChart } = renderEditableTitle({
    sliceNameOverride: 'Local revenue',
    dynamicTitle: { template: '{{chart_title}} overview', tokenMappings: {} },
  });
  await userEvent.click(
    screen.getByRole('button', { name: 'Configure chart title' }),
  );
  fireEvent.change(screen.getByLabelText('Base title'), {
    target: { value: '' },
  });
  await userEvent.click(screen.getByRole('button', { name: 'Apply' }));
  const saved = store.getState().dashboardLayout.present['CHART-ID'];
  expect(saved.meta.sliceNameOverride).toBe('');
  const reloaded: LayoutItem = JSON.parse(JSON.stringify(saved));
  reloaded.meta.sliceName = 'Net revenue';
  rerenderChart(reloaded, true);
  await userEvent.click(
    screen.getByRole('button', { name: 'Configure chart title' }),
  );
  expect(screen.getByLabelText('Base title')).toHaveValue('Net revenue');
  await userEvent.click(screen.getByRole('button', { name: 'Apply' }));
  const reapplied = store.getState().dashboardLayout.present['CHART-ID'];
  expect(reapplied.meta.sliceNameOverride).toBe('');
  const renamedAgain: LayoutItem = JSON.parse(JSON.stringify(reapplied));
  renamedAgain.meta.sliceName = 'Gross revenue';
  rerenderChart(renamedAgain);
  expect(
    screen.getByText('Gross revenue overview', { exact: true }),
  ).toBeVisible();
});

test('canceling a title draft preserves inheritance, clean state, and history', async () => {
  const { component, store, update } = renderEditableTitle({
    dynamicTitle: { template: '{{chart_title}} overview', tokenMappings: {} },
  });
  await userEvent.click(
    screen.getByRole('button', { name: 'Configure chart title' }),
  );
  fireEvent.change(screen.getByLabelText('Base title'), {
    target: { value: 'Local revenue' },
  });
  fireEvent.change(screen.getByLabelText('Title template'), {
    target: { value: '{{chart_title}} changed' },
  });
  await userEvent.click(screen.getByRole('button', { name: 'Cancel' }));
  expect(update).not.toHaveBeenCalled();
  expect(store.getState().dashboardLayout.present['CHART-ID']).toEqual(
    component,
  );
  expect(store.getState().dashboardState.hasUnsavedChanges).toBe(false);
  expect(store.getState().dashboardLayout.past).toHaveLength(0);
});

test('falls back when the backend rejects a filter in the chart scope', () => {
  const filter = createSelectNativeFilter(
    'country-filter',
    'Country',
    'country',
  );
  const store = createMockStore({
    dashboardInfo: {
      ...mockState.dashboardInfo,
      metadata: { native_filter_configuration: [filter] },
    },
    dashboardLayout: {
      ...mockState.dashboardLayout,
      present: {
        ...mockState.dashboardLayout.present,
        'CHART-ID': defaultProps.component,
      },
    },
    dataMask: {
      [filter.id]: { id: filter.id, filterState: { value: ['Brazil'] } },
    },
    charts: {
      ...mockState.charts,
      [chartId]: {
        ...mockState.charts[chartId],
        queriesResponse: [
          {
            data: [],
            rejected_filters: [
              { column: 'country', reason: 'not_in_datasource' },
            ],
          },
        ],
      },
    },
  });
  renderWrapper(store, {
    isInView: true,
    component: {
      ...defaultProps.component,
      meta: {
        ...defaultProps.component.meta,
        sliceName: 'Revenue',
        dynamicTitle: {
          template: '{{chart_title}} in {{country}}',
          tokenMappings: { country: filter.id },
        },
      },
    },
  });
  expect(screen.getByText('Revenue')).toBeVisible();
  expect(screen.queryByText('Revenue in Brazil')).not.toBeInTheDocument();
});

test.each([
  ['the localized chart name', {}, 'Receita overview', 'Revenue'],
  [
    'an override instead of the localized name',
    { sliceNameOverride: 'Local revenue' },
    'Local revenue overview',
    'Local revenue',
  ],
])(
  '{{chart_title}} resolves to %s',
  async (_, override, viewTitle, editTitle) => {
    // Chart only localizes a title equal to the chart name, which a dynamic
    // title never is, so the token itself must use the localized name.
    const store = createMockStore({
      sliceEntities: {
        ...mockState.sliceEntities,
        slices: {
          ...mockState.sliceEntities.slices,
          [chartId]: {
            ...mockState.sliceEntities.slices[chartId],
            slice_name: 'Revenue',
            localized_name: 'Receita',
          },
        },
      },
    });
    const component = {
      ...defaultProps.component,
      meta: {
        ...defaultProps.component.meta,
        sliceName: 'Revenue',
        ...override,
        dynamicTitle: {
          template: '{{chart_title}} overview',
          tokenMappings: {},
        },
      },
    };
    const { rerender } = renderWrapper(store, { component, isInView: true });
    expect(screen.getByText(viewTitle, { exact: true })).toBeVisible();
    // Chart reads edit mode from the store, so switch both, as the app does.
    act(() => {
      store.dispatch(setEditMode(true));
    });
    rerender(
      <Provider store={store}>
        <ChartHolder
          {...defaultProps}
          component={component}
          editMode
          isInView
        />
      </Provider>,
    );
    expect(screen.getByText(editTitle, { exact: true })).toBeVisible();
  },
);

test('previews the localized chart name the dashboard displays', async () => {
  const store = createMockStore({
    dashboardState: { ...mockState.dashboardState, editMode: true },
    sliceEntities: {
      ...mockState.sliceEntities,
      slices: {
        ...mockState.sliceEntities.slices,
        [chartId]: {
          ...mockState.sliceEntities.slices[chartId],
          slice_name: 'Revenue',
          localized_name: 'Receita',
        },
      },
    },
  });
  renderWrapper(store, {
    editMode: true,
    isInView: true,
    component: {
      ...defaultProps.component,
      meta: {
        ...defaultProps.component.meta,
        sliceName: 'Revenue',
        dynamicTitle: {
          template: '{{chart_title}} overview',
          tokenMappings: {},
        },
      },
    },
  });
  await userEvent.click(
    screen.getByRole('button', { name: 'Configure chart title' }),
  );
  // The editable base title stays canonical; the preview matches the dashboard.
  expect(screen.getByLabelText('Base title')).toHaveValue('Revenue');
  expect(screen.getByTestId('dynamic-title-preview')).toHaveTextContent(
    'Receita overview',
  );
});

test('does not reopen the title editor after edit mode ends', async () => {
  const store = createMockStore();
  const { rerender } = renderWrapper(store, { editMode: true, isInView: true });
  // Keep one element tree across renders so ChartHolder keeps its state.
  const renderInEditMode = (editMode: boolean) =>
    rerender(
      <Provider store={store}>
        <ChartHolder {...defaultProps} editMode={editMode} isInView />
      </Provider>,
    );
  renderInEditMode(true);
  await userEvent.click(
    screen.getByRole('button', { name: 'Configure chart title' }),
  );
  expect(screen.getByRole('dialog')).toBeInTheDocument();
  renderInEditMode(false);
  renderInEditMode(true);
  // The modal mounts asynchronously, so give a reopened editor time to appear.
  await expect(
    screen.findByRole('dialog', {}, { timeout: 1000 }),
  ).rejects.toThrow();
});

test('should render empty state', async () => {
  renderWrapper();

  expect(
    screen.getByText('No results were returned for this query'),
  ).toBeVisible();
  expect(
    screen.queryByText(
      'Make sure that the controls are configured properly and the datasource contains data for the selected time range',
    ),
  ).not.toBeInTheDocument(); // description should display only in Explore view
  expect(screen.getByRole('img', { name: 'empty' })).toBeVisible();
});

test('should render anchor link when not editing', async () => {
  const store = createMockStore();
  const { rerender } = renderWrapper(store, { editMode: false });

  expect(screen.getByTestId('dashboard-component-chart-holder')).toBeVisible();

  expect(
    screen
      .getByTestId('dashboard-component-chart-holder')
      .getElementsByClassName('anchor-link-container').length,
  ).toEqual(1);

  rerender(
    <Provider store={store}>
      <ChartHolder {...defaultProps} editMode isInView />
    </Provider>,
  );

  expect(screen.getByTestId('dashboard-component-chart-holder')).toBeVisible();

  expect(
    screen
      .getByTestId('dashboard-component-chart-holder')
      .getElementsByClassName('anchor-link-container').length,
  ).toEqual(0);
});

test('should highlight when path matches', async () => {
  const store = createMockStore({
    dashboardState: {
      ...mockState.dashboardState,
      directPathToChild: ['CHART-ID'],
    },
  });
  renderWrapper(store);

  expect(screen.getByTestId('dashboard-component-chart-holder')).toBeVisible();

  expect(screen.getByTestId('dashboard-component-chart-holder')).toHaveClass(
    'fade-out',
  );

  expect(
    screen.getByTestId('dashboard-component-chart-holder'),
  ).not.toHaveClass('fade-in');

  store.dispatch({ type: SET_DIRECT_PATH, path: ['CHART-ID'] });

  await waitFor(() => {
    expect(
      screen.getByTestId('dashboard-component-chart-holder'),
    ).not.toHaveClass('fade-out');

    expect(screen.getByTestId('dashboard-component-chart-holder')).toHaveClass(
      'fade-in',
    );
  });

  await waitFor(
    () => {
      expect(
        screen.getByTestId('dashboard-component-chart-holder'),
      ).toHaveClass('fade-out');

      expect(
        screen.getByTestId('dashboard-component-chart-holder'),
      ).not.toHaveClass('fade-in');
    },
    { timeout: 5000 },
  );
});

test('should calculate the default widthMultiple', async () => {
  const widthMultiple = 5;
  renderWrapper(createMockStore(), {
    editMode: true,
    component: {
      ...defaultProps.component,
      meta: {
        ...defaultProps.component.meta,
        width: widthMultiple,
      },
    },
  });

  expect(screen.getByTestId('dashboard-component-chart-holder')).toBeVisible();

  const [resizeContainer] = screen
    .getByTestId('dragdroppable-object')
    .getElementsByClassName('resizable-container');

  const { width: computedWidth } = getComputedStyle(resizeContainer);
  const expectedWidth =
    (defaultProps.columnWidth + GRID_GUTTER_SIZE) * widthMultiple -
    GRID_GUTTER_SIZE;

  expect(computedWidth).toEqual(`${expectedWidth}px`);
});

test('should set the resizable width to auto when parent component type is column', async () => {
  renderWrapper(createMockStore(), {
    editMode: true,
    parentComponent: {
      ...newComponentFactory(COLUMN_TYPE),
      id: 'ROW_ID',
      children: ['COLUMN_ID'],
    },
  });

  expect(screen.getByTestId('dashboard-component-chart-holder')).toBeVisible();

  const [resizeContainer] = screen
    .getByTestId('dragdroppable-object')
    .getElementsByClassName('resizable-container');

  const { width: computedWidth } = getComputedStyle(resizeContainer);

  // the width is only adjustable if the parent component is row type
  expect(computedWidth).toEqual('auto');
});

test("should override the widthMultiple if there's a column in the parent chain whose width is less than the chart", async () => {
  const widthMultiple = 10;
  const parentColumnWidth = 6;
  renderWrapper(createMockStore(), {
    editMode: true,
    component: {
      ...defaultProps.component,
      meta: {
        ...defaultProps.component.meta,
        width: widthMultiple,
      },
    },
    // Return the first column in the chain
    getComponentById: () =>
      newComponentFactory(COLUMN_TYPE, { width: parentColumnWidth }),
  });

  expect(screen.getByTestId('dashboard-component-chart-holder')).toBeVisible();

  const [resizeContainer] = screen
    .getByTestId('dragdroppable-object')
    .getElementsByClassName('resizable-container');

  const { width: computedWidth } = getComputedStyle(resizeContainer);
  const expectedWidth =
    (defaultProps.columnWidth + GRID_GUTTER_SIZE) * parentColumnWidth -
    GRID_GUTTER_SIZE;

  expect(computedWidth).toEqual(`${expectedWidth}px`);
});

test('should calculate the chartWidth', async () => {
  const widthMultiple = 7;
  const columnWidth = 250;
  renderWrapper(createMockStore(), {
    fullSizeChartId: null,
    component: {
      ...defaultProps.component,
      meta: {
        ...defaultProps.component.meta,
        width: widthMultiple,
      },
    },
    columnWidth,
  });

  expect(screen.getByTestId('dashboard-component-chart-holder')).toBeVisible();

  const container = screen.getByTestId('chart-container');

  const computedWidth = parseInt(container.getAttribute('width') || '0', 10);
  const expectedWidth = Math.floor(
    widthMultiple * columnWidth +
      (widthMultiple - 1) * GRID_GUTTER_SIZE -
      CHART_MARGIN,
  );

  expect(computedWidth).toEqual(expectedWidth);
});

test('should calculate the chartWidth on full screen mode', async () => {
  const widthMultiple = 7;
  const columnWidth = 250;
  renderWrapper(createMockStore(), {
    component: {
      ...defaultProps.component,
      meta: {
        ...defaultProps.component.meta,
        width: widthMultiple,
      },
    },
    columnWidth,
  });

  expect(screen.getByTestId('dashboard-component-chart-holder')).toBeVisible();

  const container = screen.getByTestId('chart-container');

  const computedWidth = parseInt(container.getAttribute('width') || '0', 10);
  const expectedWidth = window.innerWidth - CHART_MARGIN;

  expect(computedWidth).toEqual(expectedWidth);
});

test('should calculate the chartHeight', async () => {
  const heightMultiple = 12;
  renderWrapper(createMockStore(), {
    fullSizeChartId: null,
    component: {
      ...defaultProps.component,
      meta: {
        ...defaultProps.component.meta,
        height: heightMultiple,
      },
    },
  });

  expect(screen.getByTestId('dashboard-component-chart-holder')).toBeVisible();

  const container = screen.getByTestId('chart-container');

  const computedWidth = parseInt(container.getAttribute('height') || '0', 10);
  const expectedWidth = Math.floor(
    heightMultiple * GRID_BASE_UNIT - CHART_MARGIN - DEFAULT_HEADER_HEIGHT,
  );

  expect(computedWidth).toEqual(expectedWidth);
});

test('should calculate the chartHeight on full screen mode', async () => {
  const heightMultiple = 12;
  renderWrapper(createMockStore(), {
    component: {
      ...defaultProps.component,
      meta: {
        ...defaultProps.component.meta,
        height: heightMultiple,
      },
    },
  });

  expect(screen.getByTestId('dashboard-component-chart-holder')).toBeVisible();

  const container = screen.getByTestId('chart-container');

  const computedWidth = parseInt(container.getAttribute('height') || '0', 10);
  const expectedWidth =
    window.innerHeight - CHART_MARGIN - DEFAULT_HEADER_HEIGHT;

  expect(computedWidth).toEqual(expectedWidth);
});

function setupMobileHeightCapping() {
  const restoreMatchMedia = mockMobileMatchMedia();
  const restoreFlag = enableMobileConsumptionFlag();
  const originalInnerHeight = window.innerHeight;
  return () => {
    restoreMatchMedia();
    restoreFlag();
    Object.defineProperty(window, 'innerHeight', {
      writable: true,
      configurable: true,
      value: originalInnerHeight,
    });
  };
}

test('caps an authored height taller than the viewport to fit within it', async () => {
  const restoreMobileHeightCapping = setupMobileHeightCapping();
  try {
    Object.defineProperty(window, 'innerHeight', {
      writable: true,
      configurable: true,
      value: 812,
    });
    const authoredHeight = 200;

    renderWrapper(createMockStore(), {
      fullSizeChartId: null,
      editMode: false,
      component: {
        ...defaultProps.component,
        meta: {
          ...defaultProps.component.meta,
          height: authoredHeight,
        },
      },
    });

    const container = screen.getByTestId('chart-container');
    const computedHeight = parseInt(
      container.getAttribute('height') || '0',
      10,
    );

    const maxUnits = Math.floor((812 - MOBILE_CHROME_HEIGHT) / GRID_BASE_UNIT);
    const cappedHeightMultiple = Math.min(authoredHeight, maxUnits);
    const expectedHeight = Math.floor(
      cappedHeightMultiple * GRID_BASE_UNIT -
        CHART_MARGIN -
        DEFAULT_HEADER_HEIGHT,
    );

    expect(cappedHeightMultiple).toBeLessThan(authoredHeight);
    expect(computedHeight).toEqual(expectedHeight);
  } finally {
    restoreMobileHeightCapping();
  }
});

test('floors the capped height at GRID_MIN_ROW_UNITS on very short viewports', async () => {
  const restoreMobileHeightCapping = setupMobileHeightCapping();
  try {
    Object.defineProperty(window, 'innerHeight', {
      writable: true,
      configurable: true,
      value: 200,
    });
    const authoredHeight = 200;

    renderWrapper(createMockStore(), {
      fullSizeChartId: null,
      editMode: false,
      component: {
        ...defaultProps.component,
        meta: {
          ...defaultProps.component.meta,
          height: authoredHeight,
        },
      },
    });

    const container = screen.getByTestId('chart-container');
    const computedHeight = parseInt(
      container.getAttribute('height') || '0',
      10,
    );

    // The rendered chart further clamps to a 20px floor of its own, which
    // kicks in here since the grid-unit floor alone would compute negative.
    const expectedHeight = Math.max(
      Math.floor(
        GRID_MIN_ROW_UNITS * GRID_BASE_UNIT -
          CHART_MARGIN -
          DEFAULT_HEADER_HEIGHT,
      ),
      20,
    );

    expect(computedHeight).toEqual(expectedHeight);
  } finally {
    restoreMobileHeightCapping();
  }
});

test('does not cap the authored height while in edit mode', async () => {
  const restoreMobileHeightCapping = setupMobileHeightCapping();
  try {
    Object.defineProperty(window, 'innerHeight', {
      writable: true,
      configurable: true,
      value: 812,
    });
    const authoredHeight = 200;

    renderWrapper(createMockStore(), {
      fullSizeChartId: null,
      editMode: true,
      component: {
        ...defaultProps.component,
        meta: {
          ...defaultProps.component.meta,
          height: authoredHeight,
        },
      },
    });

    const container = screen.getByTestId('chart-container');
    const computedHeight = parseInt(
      container.getAttribute('height') || '0',
      10,
    );
    const expectedHeight = Math.floor(
      authoredHeight * GRID_BASE_UNIT - CHART_MARGIN - DEFAULT_HEADER_HEIGHT,
    );

    expect(computedHeight).toEqual(expectedHeight);
  } finally {
    restoreMobileHeightCapping();
  }
});

test('should call deleteComponent when deleted', async () => {
  const deleteComponent = jest.fn();
  const store = createMockStore();
  const { rerender } = renderWrapper(store, {
    editMode: false,
    fullSizeChartId: null,
    deleteComponent,
  });

  expect(
    screen.queryByTestId('dashboard-delete-component-button'),
  ).not.toBeInTheDocument();

  rerender(
    <Provider store={store}>
      <ChartHolder
        {...defaultProps}
        deleteComponent={deleteComponent}
        fullSizeChartId={null}
        editMode
        isInView
      />
    </Provider>,
  );

  expect(
    screen.getByTestId('dashboard-delete-component-button'),
  ).toBeInTheDocument();

  await userEvent.hover(screen.getByTestId('dashboard-component-chart-holder'));

  fireEvent.click(
    screen.getByTestId('dashboard-delete-component-button').firstElementChild!,
  );
  expect(deleteComponent).toHaveBeenCalledTimes(1);
});

test('puts the CSS ID and well-formed classes on the chart holder', () => {
  const { component } = defaultProps;
  renderWrapper(createMockStore(), {
    component: {
      ...component,
      meta: { ...component.meta, cssId: 'sales', cssClass: 'region bad;}name' },
    },
  });

  const holder = screen.getByTestId('dashboard-component-chart-holder');
  expect(holder).toHaveAttribute('id', 'sales');
  expect(holder).toHaveClass('region', `dashboard-chart-id-${chartId}`);
  expect(holder).not.toHaveClass('bad;}name');
});

test('offers the CSS settings in edit mode only', () => {
  const { unmount } = renderWrapper();
  expect(
    screen.queryByRole('button', { name: 'CSS ID and classes' }),
  ).not.toBeInTheDocument();
  unmount();

  renderWrapper(createMockStore(), { editMode: true });
  expect(
    screen.getByRole('button', { name: 'CSS ID and classes' }),
  ).toBeInTheDocument();
});
