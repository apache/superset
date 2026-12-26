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
/**
 * Datasource resolution from the real default-selection path: a NEW filter on a
 * dashboard whose charts use a semantic view, with Redux state shaped like the
 * dashboard-datasets payload. Routes are registered exactly; a SQL-dataset
 * request for a semantic view's id is a tripwire that fails the test rather
 * than being answered by a catch-all mock.
 */
import {
  ChartCustomization,
  ChartCustomizationType,
  DatasourceType,
  Filter,
  NativeFilterType,
  Preset,
} from '@superset-ui/core';
import { GenericDataType } from '@apache-superset/core/common';
import { buildNativeFilter } from 'spec/fixtures/mockNativeFilters';
import fetchMock from 'fetch-mock';
import {
  dashboardCharts,
  dashboardDatasources,
  MockDashboardDatasource,
  semanticViewDimensions,
  semanticViewEntry,
  sqlDatasetEntry,
  sqlDatasetResult,
} from 'spec/fixtures/mockSemanticDashboardDatasources';
import reducerIndex from 'spec/helpers/reducerIndex';
import {
  act,
  createStore,
  fireEvent,
  render,
  screen,
  userEvent,
  waitFor,
  within,
} from 'spec/helpers/testing-library';
import type { Store } from 'redux';
import { ToastType } from 'src/components/MessageToasts/types';
import { setDatasources } from 'src/dashboard/actions/datasources';
import type {
  DashboardInfo,
  DashboardLayout,
  Datasource,
} from 'src/dashboard/types';
import {
  useDashboardInfoStore,
  useDashboardLayoutStore,
} from 'src/dashboard/stores';
import {
  RangeFilterPlugin,
  SelectFilterPlugin,
  TimeColumnFilterPlugin,
  TimeFilterPlugin,
  TimeGrainFilterPlugin,
} from 'src/filters/components';
import { ChartCustomizationDynamicGroupBy } from 'src/chartCustomizations/components';
import { ChartCustomizationPlugins } from 'src/constants';
import { supersetGetCache } from 'src/utils/cachedSupersetGet';
import FiltersConfigModal, {
  FiltersConfigModalProps,
} from './FiltersConfigModal';

class FilterPreset extends Preset {
  constructor() {
    super({
      name: 'Native filters',
      plugins: [
        new SelectFilterPlugin().configure({ key: 'filter_select' }),
        new RangeFilterPlugin().configure({ key: 'filter_range' }),
        new TimeFilterPlugin().configure({ key: 'filter_time' }),
        new TimeColumnFilterPlugin().configure({ key: 'filter_timecolumn' }),
        new TimeGrainFilterPlugin().configure({ key: 'filter_timegrain' }),
        new ChartCustomizationDynamicGroupBy().configure({
          key: ChartCustomizationPlugins.DynamicGroupBy,
        }),
      ],
    });
  }
}

const VIEW_ID = 2;
const VIEW_NAME = 'Orders View';

const props: FiltersConfigModalProps = {
  isOpen: true,
  createNewOnOpen: true,
  onSave: jest.fn(),
  onCancel: jest.fn(),
};

const structureRoute = (id: number) =>
  `glob:*/api/v1/semantic_view/${id}/structure`;

/** URLs of forbidden requests, recorded by tripwire routes. */
let forbiddenRequests: string[] = [];

/**
 * Fail-closed guard: any request to `/api/v1/dataset/<id>` (with or without a
 * query string) is recorded. By default it is answered with 500; pass a body to
 * model a readable same-id SQL dataset whose data must never leak into a
 * semantic-view filter. Tests assert the list is empty, so a mis-typed binding
 * fails the test for the intended reason.
 */
const forbidDatasetRequests = (id: number, body?: object) => {
  fetchMock.get(
    `glob:*/api/v1/dataset/${id}*`,
    ({ url }: { url: string }) => {
      forbiddenRequests.push(url);
      return body ?? 500;
    },
    { name: `forbidden-dataset-${id}` },
  );
};

const mockSemanticViewStructure = (
  id: number,
  name = VIEW_NAME,
  version: string | null = null,
) => {
  fetchMock.get(structureRoute(id), {
    result: {
      name,
      semantic_selection_version: version,
      description: null,
      cache_timeout: null,
      dimensions: semanticViewDimensions.map(dimension => ({
        ...dimension,
        description: null,
        grain: null,
      })),
      metrics: [{ name: 'Orders.count', type: 'int64', definition: 'count' }],
    },
  });
};

const mockChartData = () => {
  fetchMock.post('glob:*/api/v1/chart/data*', {
    result: [
      {
        status: 'success',
        data: [{ 'Orders.status': 'shipped' }],
        applied_filters: [],
      },
    ],
  });
};

/** The datasource of every default-value query posted so far. */
const chartDataDatasources = () =>
  fetchMock.callHistory
    .calls('glob:*/api/v1/chart/data*')
    .map(({ options }) => JSON.parse(String(options.body)).datasource);

const mockCombinedDatasourceList = (items: object[]) => {
  fetchMock.get(
    'glob:*/api/v1/datasource/?q=*',
    { result: items, count: items.length },
    { name: 'datasource-list' },
  );
};

const stateFor = (
  datasources: Record<string, MockDashboardDatasource>,
  chartUids: string[],
  savedFilters: Filter[] = [],
  savedCustomizations: ChartCustomization[] = [],
) => ({
  datasources,
  charts: dashboardCharts(...chartUids),
  dashboardLayout: { present: {}, past: [], future: [] },
  dashboardInfo: {
    metadata: {
      native_filter_configuration: savedFilters,
      chart_customization_config: savedCustomizations,
    },
  },
});

const semanticOnlyState = () =>
  stateFor(dashboardDatasources(semanticViewEntry(VIEW_ID)), [
    `${VIEW_ID}__semantic_view`,
    `${VIEW_ID}__semantic_view`,
  ]);

const renderModal = (
  initialState: ReturnType<typeof stateFor>,
  modalProps: FiltersConfigModalProps = props,
) => {
  const store = createStore(initialState, reducerIndex);
  // The modal reads dashboardInfo and the layout from Zustand; datasources,
  // charts and toasts stay in Redux.
  useDashboardInfoStore.setState({
    dashboardInfo: initialState.dashboardInfo as unknown as DashboardInfo,
  });
  useDashboardLayoutStore.setState({
    layout: initialState.dashboardLayout.present as DashboardLayout,
  });
  return {
    store,
    ...render(<FiltersConfigModal {...modalProps} />, {
      store,
      useDnd: true,
      useRedux: true,
    }),
  };
};

const dangerToasts = (store: Store) =>
  (
    store.getState().messageToasts as { toastType: string; text: string }[]
  ).filter(({ toastType }) => toastType === ToastType.Danger);

/**
 * Waits until the form has asked for the bound datasource's metadata through
 * either endpoint, so the tripwire assertion that follows reports a forbidden
 * request by its URL instead of timing out on a missing field.
 */
const waitForDatasourceRequest = (id: number) =>
  waitFor(() =>
    expect(
      fetchMock.callHistory.called(structureRoute(id)) ||
        forbiddenRequests.length > 0,
    ).toBe(true),
  );

const findDatasourceField = () =>
  screen.findByTestId('filters-config-modal__datasource-input');

const openColumnOptions = async () => {
  await userEvent.click(
    await screen.findByRole('combobox', { name: 'Column select' }),
  );
};

beforeAll(() => {
  new FilterPreset().register();
});

beforeEach(() => {
  window.featureFlags = { SEMANTIC_LAYERS: true } as never;
  forbiddenRequests = [];
  supersetGetCache.clear();
  mockCombinedDatasourceList([
    { id: VIEW_ID, table_name: VIEW_NAME, kind: 'semantic_view' },
  ]);
  mockChartData();
});

afterEach(() => {
  fetchMock.removeRoutes();
  fetchMock.clearHistory();
  supersetGetCache.clear();
  window.featureFlags = {} as never;
});

const SQL_COLUMNS_PROJECTION =
  '?q=(columns:!(columns.column_name,columns.is_dttm,columns.type_generic,columns.filterable))';
const SQL_DETAILS_PROJECTION =
  '?q=(columns:!(columns.column_name,columns.expression,columns.filterable,columns.is_dttm,columns.type,columns.type_generic,columns.verbose_name,database.id,database.database_name,datasource_type,filter_select_enabled,id,is_sqllab_view,main_dttm_col,metrics.metric_name,metrics.verbose_name,partition_filter_mapping,schema,sql,table_name,time_grain_sqla))';

/** Records every SQL-dataset request for an id that may legitimately be read. */
const allowDatasetRequests = (id: number, tableName = 'sql_orders') => {
  const urls: string[] = [];
  fetchMock.get(
    `glob:*/api/v1/dataset/${id}?*`,
    ({ url }: { url: string }) => {
      urls.push(url);
      return sqlDatasetResult(id, tableName);
    },
    { name: `dataset-${id}` },
  );
  return urls;
};

/** The most recently opened, still-visible select dropdown. */
const openDropdown = () => {
  const dropdowns = Array.from(
    // eslint-disable-next-line testing-library/no-node-access
    document.querySelectorAll<HTMLElement>(
      '.ant-select-dropdown:not(.ant-select-dropdown-hidden)',
    ),
  );
  return dropdowns[dropdowns.length - 1];
};

/** Picks an option from the most recently opened select dropdown. */
const pickOpenOption = async (text: string) => {
  const option = await waitFor(() => within(openDropdown()).getByText(text));
  await userEvent.click(option);
};

/** The selected value shown by the column select, if any. */
const selectedColumn = () =>
  screen
    .getByRole('combobox', { name: 'Column select' })
    // eslint-disable-next-line testing-library/no-node-access
    .closest('.ant-select')
    // eslint-disable-next-line testing-library/no-node-access
    ?.querySelector('.ant-select-content-has-value, .ant-select-selection-item')
    ?.getAttribute('title') ?? null;

const chooseDatasource = async (label: string) => {
  await userEvent.click(
    within(await findDatasourceField()).getByRole('combobox', {
      name: /^datasource/i,
    }),
  );
  await pickOpenOption(label);
};

const sqlListItem = (id: number, tableName = 'sql_orders') => ({
  id,
  table_name: tableName,
  kind: 'table',
  schema: 'public',
  database: { database_name: 'examples' },
});

const selectFilterType = async (current: RegExp, next: RegExp) => {
  await userEvent.click(screen.getByText(current));
  await userEvent.click(await screen.findByText(next));
};

const savedSemanticFilter = (
  id: string,
  name: string,
  datasetId: number,
  datasourceType: DatasourceType,
  column: string,
): Filter => ({
  ...buildNativeFilter(id, name, []),
  type: NativeFilterType.NativeFilter,
  description: '',
  targets: [{ datasetId, datasourceType, column: { name: column } }],
});

test('the semantic field warning wraps its action in narrow modal content', async () => {
  forbidDatasetRequests(VIEW_ID);
  mockSemanticViewStructure(VIEW_ID, VIEW_NAME, 'member-id-v1');
  const legacyFilter = savedSemanticFilter(
    'NATIVE_FILTER-semantic',
    'Status',
    VIEW_ID,
    DatasourceType.SemanticView,
    'Orders.status',
  );
  renderModal(
    stateFor(
      dashboardDatasources(semanticViewEntry(VIEW_ID)),
      [`${VIEW_ID}__semantic_view`],
      [legacyFilter],
    ),
    { ...props, createNewOnOpen: false },
  );

  const warning = await screen.findByRole('alert');
  expect(
    within(warning).getByText('Choose current semantic filter fields'),
  ).toBeInTheDocument();
  const section = warning.querySelector('.ant-alert-section') as HTMLElement;
  const actions = warning.querySelector('.ant-alert-actions') as HTMLElement;
  expect(warning.style.flexWrap).toBe('wrap');
  expect(section.style.flex).toBe('1 1 0%');
  expect(actions.style.maxWidth).toBe('100%');
  expect(actions.style.flexBasis).toBe('100%');
  expect(actions.style.order).toBe('1');
  const button = within(warning).getByRole('button', {
    name: 'Start field selection',
  });
  expect(actions).toContainElement(button);
  expect(button).toHaveStyleRule('min-height', '32px');
  expect(button).toHaveStyleRule('padding-block', '4px');
});

const saveAndCapture = async (onSave: jest.Mock, name = 'Status') => {
  const nameInput = screen.getByRole('textbox', { name: /^filter name$/i });
  await userEvent.clear(nameInput);
  await userEvent.type(nameInput, name);
  // The name change is debounced; the sidebar title confirms it registered.
  await waitFor(() =>
    expect(
      within(screen.getByTestId('filter-title-container')).getByText(name),
    ).toBeInTheDocument(),
  );
  await userEvent.click(screen.getByRole('button', { name: /^save$/i }));
  await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
  return onSave.mock.calls[0][0];
};

test('a new filter on a semantic-view dashboard binds to the semantic view by type', async () => {
  forbidDatasetRequests(VIEW_ID);
  mockSemanticViewStructure(VIEW_ID);

  renderModal(semanticOnlyState());

  await waitForDatasourceRequest(VIEW_ID);
  expect(forbiddenRequests).toEqual([]);
  expect(
    await within(await findDatasourceField()).findByText(VIEW_NAME),
  ).toBeInTheDocument();
  await openColumnOptions();
  expect(await screen.findByText('Orders.status')).toBeInTheDocument();
  expect(forbiddenRequests).toEqual([]);
});

test.each([
  ['Numerical range', /^numerical range$/i],
  ['Time column', /^time column$/i],
  ['Time grain', /^time grain$/i],
])(
  'a new %s filter on a semantic-view dashboard binds to the semantic view',
  async (_label, filterType) => {
    forbidDatasetRequests(VIEW_ID);
    mockSemanticViewStructure(VIEW_ID);

    renderModal(semanticOnlyState());
    await waitForDatasourceRequest(VIEW_ID);
    await selectFilterType(/^value$/i, filterType);

    expect(
      await within(await findDatasourceField()).findByText(VIEW_NAME),
    ).toBeInTheDocument();
    expect(forbiddenRequests).toEqual([]);
  },
);

test('a semantic-only dashboard does not offer Dynamic group by', async () => {
  forbidDatasetRequests(VIEW_ID);
  mockSemanticViewStructure(VIEW_ID);

  renderModal(semanticOnlyState(), { ...props, createNewOnOpen: false });
  await userEvent.hover(screen.getByTestId('new-item-dropdown-button'));
  // userEvent.click would move the pointer into the hover dropdown and
  // schedule a delayed re-open whose autoFocus steals focus from the next
  // select, closing it before its option can be clicked.
  fireEvent.click(await screen.findByText('Add display control'));
  await userEvent.click(
    await screen.findByRole('combobox', { name: 'Customization type' }),
  );
  expect(screen.queryByText('Dynamic group by')).not.toBeInTheDocument();
});

test('an ordinary-dataset dashboard still offers Dynamic group by', async () => {
  allowDatasetRequests(7);
  renderModal(
    stateFor(dashboardDatasources(sqlDatasetEntry(7)), ['7__table']),
    { ...props, createNewOnOpen: false },
  );
  await userEvent.hover(screen.getByTestId('new-item-dropdown-button'));
  fireEvent.click(await screen.findByText('Add display control'));
  await userEvent.click(
    await screen.findByRole('combobox', { name: 'Customization type' }),
  );
  expect(await screen.findByText('Dynamic group by')).toBeInTheDocument();
});

test('an empty dashboard still offers Dynamic group by for a future SQL dataset', async () => {
  renderModal(stateFor({}, []), { ...props, createNewOnOpen: false });
  await userEvent.hover(screen.getByTestId('new-item-dropdown-button'));
  fireEvent.click(await screen.findByText('Add display control'));
  await userEvent.click(
    await screen.findByRole('combobox', { name: 'Customization type' }),
  );
  expect(await screen.findByText('Dynamic group by')).toBeInTheDocument();
});

test('Dynamic group by defaults to an ordinary dataset on a mixed dashboard', async () => {
  allowDatasetRequests(7);
  mockSemanticViewStructure(VIEW_ID);
  renderModal(
    stateFor(
      dashboardDatasources(sqlDatasetEntry(7), semanticViewEntry(VIEW_ID)),
      [`${VIEW_ID}__semantic_view`, `${VIEW_ID}__semantic_view`, '7__table'],
    ),
    { ...props, createNewOnOpen: false },
  );
  await userEvent.hover(screen.getByTestId('new-item-dropdown-button'));
  fireEvent.click(await screen.findByText('Add display control'));
  await userEvent.click(
    await screen.findByRole('combobox', { name: 'Customization type' }),
  );
  await userEvent.click(await screen.findByText('Dynamic group by'));
  expect(
    await within(await findDatasourceField()).findByText('sql_orders'),
  ).toBeInTheDocument();
});

test('a saved semantic Dynamic group by is shown as an unsupported removable control', async () => {
  mockSemanticViewStructure(VIEW_ID);
  const savedControl: ChartCustomization = {
    id: 'CHART_CUSTOMIZATION-saved-semantic',
    name: 'Group by',
    type: ChartCustomizationType.ChartCustomization,
    filterType: ChartCustomizationPlugins.DynamicGroupBy,
    targets: [
      { datasetId: VIEW_ID, datasourceType: DatasourceType.SemanticView },
    ],
    scope: { rootPath: [], excluded: [] },
    controlValues: {},
    defaultDataMask: {},
  };
  renderModal(
    stateFor(
      dashboardDatasources(semanticViewEntry(VIEW_ID)),
      [`${VIEW_ID}__semantic_view`],
      [],
      [savedControl],
    ),
    {
      ...props,
      createNewOnOpen: false,
      initialFilterId: savedControl.id,
    },
  );
  expect(
    await screen.findByText(
      'Dynamic group by is not supported on semantic views. Remove this display control to stop storing it.',
    ),
  ).toBeInTheDocument();
  expect(
    screen.queryByRole('combobox', { name: 'Customization type' }),
  ).not.toBeInTheDocument();
  expect(screen.queryByText('Datasource is required')).not.toBeInTheDocument();
  expect(
    within(screen.getByTestId('customization-title-container')).getByRole(
      'button',
      { name: 'Remove customization' },
    ),
  ).toBeInTheDocument();
  expect(fetchMock.callHistory.called(structureRoute(VIEW_ID))).toBe(false);
});

test('editing another filter saves with a hidden semantic group-by preserved', async () => {
  const onSave = jest.fn().mockResolvedValue(undefined);
  const savedControl: ChartCustomization = {
    id: 'CHART_CUSTOMIZATION-hidden-semantic',
    name: 'Saved group by',
    type: ChartCustomizationType.ChartCustomization,
    filterType: ChartCustomizationPlugins.DynamicGroupBy,
    targets: [
      { datasetId: VIEW_ID, datasourceType: DatasourceType.SemanticView },
    ],
    scope: { rootPath: [], excluded: [] },
    controlValues: { enableEmptyFilter: true },
    defaultDataMask: { filterState: { value: ['Orders.status'] } },
  };
  const filter = savedSemanticFilter(
    'NATIVE_FILTER-status',
    'Status',
    VIEW_ID,
    DatasourceType.SemanticView,
    'Orders.status',
  );
  mockSemanticViewStructure(VIEW_ID);
  const state = stateFor(
    dashboardDatasources(semanticViewEntry(VIEW_ID)),
    [`${VIEW_ID}__semantic_view`],
    [filter],
    [savedControl],
  );
  renderModal(state, {
    ...props,
    onSave,
    createNewOnOpen: false,
    initialFilterId: savedControl.id,
  });
  await userEvent.click(
    within(screen.getByTestId('filter-title-container')).getByText('Status'),
  );
  const changes = await saveAndCapture(onSave, 'Updated status');
  expect(changes.filterChanges.modified[0].name).toBe('Updated status');
  expect(changes.customizationChanges).toBeUndefined();
  expect(state.dashboardInfo.metadata.chart_customization_config).toEqual([
    savedControl,
  ]);
});

test('a same-id SQL dataset never supplies data to a semantic-view default', async () => {
  forbidDatasetRequests(VIEW_ID, sqlDatasetResult(VIEW_ID));
  mockSemanticViewStructure(VIEW_ID);

  renderModal(semanticOnlyState());
  await waitForDatasourceRequest(VIEW_ID);
  expect(
    await within(await findDatasourceField()).findByText(VIEW_NAME),
  ).toBeInTheDocument();
  await openColumnOptions();
  expect(await screen.findByText('Orders.status')).toBeInTheDocument();

  expect(screen.queryByText('sql_orders')).not.toBeInTheDocument();
  expect(screen.queryByText('sql_only_column')).not.toBeInTheDocument();
  expect(forbiddenRequests).toEqual([]);
});

test('a saved semantic-view filter never loads the same-id SQL dataset', async () => {
  forbidDatasetRequests(VIEW_ID, sqlDatasetResult(VIEW_ID));
  mockSemanticViewStructure(VIEW_ID);
  const filter = savedSemanticFilter(
    'NATIVE_FILTER-semantic',
    'Status',
    VIEW_ID,
    DatasourceType.SemanticView,
    'Orders.status',
  );

  renderModal(
    stateFor(
      dashboardDatasources(semanticViewEntry(VIEW_ID)),
      [`${VIEW_ID}__semantic_view`],
      [filter],
    ),
    { ...props, createNewOnOpen: false },
  );

  await waitForDatasourceRequest(VIEW_ID);
  expect(
    await within(await findDatasourceField()).findByText(VIEW_NAME),
  ).toBeInTheDocument();
  expect(screen.queryByText('sql_orders')).not.toBeInTheDocument();
  expect(forbiddenRequests).toEqual([]);
});

test('saving a default semantic-view filter records the semantic-view target', async () => {
  forbidDatasetRequests(VIEW_ID);
  mockSemanticViewStructure(VIEW_ID);
  const onSave = jest.fn().mockResolvedValue(undefined);

  renderModal(semanticOnlyState(), { ...props, onSave });
  await waitForDatasourceRequest(VIEW_ID);
  await openColumnOptions();
  await userEvent.click(await screen.findByText('Orders.status'));

  const { filterChanges } = await saveAndCapture(onSave);
  const [saved] = filterChanges.modified;
  expect(saved.targets).toEqual([
    {
      datasetId: VIEW_ID,
      datasourceType: DatasourceType.SemanticView,
      column: { name: 'Orders.status' },
    },
  ]);
  expect(forbiddenRequests).toEqual([]);
});

test('a new versioned semantic filter saves current selections without a legacy banner', async () => {
  mockSemanticViewStructure(VIEW_ID, VIEW_NAME, 'member-id-v1');
  const onSave = jest.fn().mockResolvedValue(undefined);
  const { unmount } = renderModal(semanticOnlyState(), { ...props, onSave });
  await waitForDatasourceRequest(VIEW_ID);
  await openColumnOptions();
  await pickOpenOption('Orders.status');
  expect(
    screen.queryByText('Choose current semantic filter fields'),
  ).not.toBeInTheDocument();
  expect(screen.getByText('Exact match (IN)')).toBeInTheDocument();
  fetchMock.callHistory.clear();
  await userEvent.click(
    screen.getByRole('checkbox', { name: /^filter has default value/i }),
  );
  await waitFor(() => expect(chartDataDatasources().length).toBeGreaterThan(0));
  fetchMock.callHistory
    .calls('glob:*/api/v1/chart/data*')
    .forEach(({ options }) => {
      const query = JSON.parse(String(options.body));
      expect(query.datasource).toEqual({
        id: VIEW_ID,
        type: DatasourceType.SemanticView,
      });
      expect(query.form_data.semantic_selection_version).toBe('member-id-v1');
      expect(query.queries[0].extras.semantic_selection_version).toBe(
        'member-id-v1',
      );
    });
  await userEvent.click(
    screen.getByRole('checkbox', { name: /^filter has default value/i }),
  );
  const { filterChanges } = await saveAndCapture(onSave);
  expect(filterChanges.modified[0].targets[0]).toEqual({
    datasetId: VIEW_ID,
    datasourceType: DatasourceType.SemanticView,
    column: { name: 'Orders.status' },
    semantic_selection_version: 'member-id-v1',
  });
  unmount();
  renderModal(
    stateFor(
      dashboardDatasources(semanticViewEntry(VIEW_ID)),
      [`${VIEW_ID}__semantic_view`],
      [filterChanges.modified[0]],
    ),
    { ...props, createNewOnOpen: false },
  );
  expect(await screen.findByText('Orders.status')).toBeInTheDocument();
  expect(
    screen.queryByText('Choose current semantic filter fields'),
  ).not.toBeInTheDocument();
  expect(screen.getByText('Exact match (IN)')).toBeInTheDocument();
});

test('a new versioned semantic range filter does not need legacy migration', async () => {
  mockSemanticViewStructure(VIEW_ID, VIEW_NAME, 'member-id-v1');
  const onSave = jest.fn().mockResolvedValue(undefined);
  renderModal(semanticOnlyState(), { ...props, onSave });
  await waitForDatasourceRequest(VIEW_ID);
  await selectFilterType(/^value$/i, /^numerical range$/i);
  await openColumnOptions();
  await pickOpenOption('Orders.amount');
  expect(
    await within(await findDatasourceField()).findByText(VIEW_NAME),
  ).toBeInTheDocument();
  expect(
    screen.queryByText('Choose current semantic filter fields'),
  ).not.toBeInTheDocument();
  const { filterChanges } = await saveAndCapture(onSave, 'Amount');
  expect(filterChanges.modified[0].targets[0]).toEqual(
    expect.objectContaining({
      datasourceType: DatasourceType.SemanticView,
      semantic_selection_version: 'member-id-v1',
      column: { name: 'Orders.amount' },
    }),
  );
});

test('switching back to a semantic view does not certify a retained sort metric', async () => {
  mockSemanticViewStructure(VIEW_ID, VIEW_NAME, 'member-id-v1');
  allowDatasetRequests(7);
  fetchMock.removeRoute('datasource-list');
  mockCombinedDatasourceList([
    sqlListItem(7),
    { id: VIEW_ID, table_name: VIEW_NAME, kind: 'semantic_view' },
  ]);
  renderModal(semanticOnlyState());
  await waitForDatasourceRequest(VIEW_ID);
  await userEvent.click(
    await screen.findByRole('checkbox', { name: 'Sort filter values' }),
  );
  await userEvent.click(screen.getByRole('combobox', { name: 'Sort metric' }));
  await pickOpenOption('Orders.count');
  await chooseDatasource('sql_orders');
  expect(
    await within(await findDatasourceField()).findByText('sql_orders'),
  ).toBeInTheDocument();
  await chooseDatasource(VIEW_NAME);
  expect(
    await screen.findByRole('button', { name: 'Start field selection' }),
  ).toBeInTheDocument();
});

const SAVE_BLOCKED_TEXT = /cannot be saved until you start field selection/i;

const saveButton = () => screen.getByRole('button', { name: /^save$/i });

/** A dashboard with SQL dataset 7 and the semantic view, both selectable. */
const mixedState = (savedFilters: Filter[]) => {
  allowDatasetRequests(7);
  fetchMock.removeRoute('datasource-list');
  mockCombinedDatasourceList([
    sqlListItem(7),
    { id: VIEW_ID, table_name: VIEW_NAME, kind: 'semantic_view' },
  ]);
  return stateFor(
    dashboardDatasources(sqlDatasetEntry(7), semanticViewEntry(VIEW_ID)),
    ['7__table', `${VIEW_ID}__semantic_view`],
    savedFilters,
  );
};

const savedOnView = (id: string, version?: string) => {
  const filter = savedSemanticFilter(
    id,
    'Status',
    VIEW_ID,
    DatasourceType.SemanticView,
    'Orders.status',
  );
  filter.targets[0].semantic_selection_version = version;
  return filter;
};

test('a saved filter re-pointed at a semantic view cannot save until Start and reselection', async () => {
  mockSemanticViewStructure(VIEW_ID, VIEW_NAME, 'member-id-v1');
  const onSave = jest.fn().mockResolvedValue(undefined);
  renderModal(
    mixedState([
      savedSemanticFilter(
        'NATIVE_FILTER-repoint',
        'Status',
        7,
        DatasourceType.Table,
        'sql_only_column',
      ),
    ]),
    { ...props, onSave, createNewOnOpen: false },
  );
  await chooseDatasource(VIEW_NAME);
  await openColumnOptions();
  await pickOpenOption('Orders.status');
  // The banner says, before any save attempt, that this control is blocked.
  expect(await screen.findByText(SAVE_BLOCKED_TEXT)).toBeInTheDocument();
  await userEvent.click(saveButton());
  await waitFor(() => expect(saveButton()).toBeDisabled());
  expect(onSave).not.toHaveBeenCalled();

  await userEvent.click(
    screen.getByRole('button', { name: 'Start field selection' }),
  );
  await openColumnOptions();
  await pickOpenOption('Orders.status');
  const { filterChanges } = await saveAndCapture(onSave);
  expect(filterChanges.modified[0].targets[0]).toEqual({
    datasetId: VIEW_ID,
    datasourceType: DatasourceType.SemanticView,
    column: { name: 'Orders.status' },
    semantic_selection_version: 'member-id-v1',
  });
});

test('a re-pointed filter that goes back to its SQL dataset saves normally', async () => {
  mockSemanticViewStructure(VIEW_ID, VIEW_NAME, 'member-id-v1');
  const onSave = jest.fn().mockResolvedValue(undefined);
  renderModal(
    mixedState([
      savedSemanticFilter(
        'NATIVE_FILTER-revert',
        'Status',
        7,
        DatasourceType.Table,
        'sql_only_column',
      ),
    ]),
    { ...props, onSave, createNewOnOpen: false },
  );
  await chooseDatasource(VIEW_NAME);
  await openColumnOptions();
  await pickOpenOption('Orders.status');
  await userEvent.click(saveButton());
  await waitFor(() => expect(saveButton()).toBeDisabled());
  await chooseDatasource('sql_orders');
  await openColumnOptions();
  await pickOpenOption('sql_only_column');
  const { filterChanges } = await saveAndCapture(onSave, 'SQL status');
  expect(filterChanges.modified[0].targets[0]).toEqual({
    datasetId: 7,
    datasourceType: DatasourceType.Table,
    column: { name: 'sql_only_column' },
  });
});

test.each([undefined, 'old-member-format'])(
  'an untouched saved semantic filter with version %s does not block saving',
  async version => {
    mockSemanticViewStructure(VIEW_ID, VIEW_NAME, 'member-id-v1');
    const onSave = jest.fn().mockResolvedValue(undefined);
    renderModal(
      stateFor(
        dashboardDatasources(semanticViewEntry(VIEW_ID)),
        [`${VIEW_ID}__semantic_view`],
        [savedOnView('NATIVE_FILTER-legacy', version)],
      ),
      { ...props, onSave, createNewOnOpen: false },
    );
    // The legacy banner is shown, but only as advice.
    await screen.findByRole('button', { name: 'Start field selection' });
    expect(screen.queryByText(SAVE_BLOCKED_TEXT)).not.toBeInTheDocument();
    const { filterChanges } = await saveAndCapture(onSave, 'Renamed');
    const [target] = filterChanges.modified[0].targets;
    expect(target.column).toEqual({ name: 'Orders.status' });
    // Never stamped automatically: its selections were made under the old format.
    expect(target.semantic_selection_version).toBe(version);
  },
);

test.each([undefined, 'old-member-format'])(
  'a saved semantic filter with version %s whose column changed cannot save before Start',
  async version => {
    mockSemanticViewStructure(VIEW_ID, VIEW_NAME, 'member-id-v1');
    const onSave = jest.fn().mockResolvedValue(undefined);
    renderModal(
      stateFor(
        dashboardDatasources(semanticViewEntry(VIEW_ID)),
        [`${VIEW_ID}__semantic_view`],
        [savedOnView('NATIVE_FILTER-legacy-column', version)],
      ),
      { ...props, onSave, createNewOnOpen: false },
    );
    await screen.findByRole('button', { name: 'Start field selection' });
    await openColumnOptions();
    await pickOpenOption('Orders.amount');
    expect(await screen.findByText(SAVE_BLOCKED_TEXT)).toBeInTheDocument();
    await userEvent.click(saveButton());
    await waitFor(() => expect(saveButton()).toBeDisabled());
    expect(onSave).not.toHaveBeenCalled();
    // Choosing the saved column again lifts the block without a reset.
    await openColumnOptions();
    await pickOpenOption('Orders.status');
    await waitFor(() =>
      expect(screen.queryByText(SAVE_BLOCKED_TEXT)).not.toBeInTheDocument(),
    );
    const { filterChanges } = await saveAndCapture(onSave);
    expect(
      filterChanges.modified[0].targets[0].semantic_selection_version,
    ).toBe(version);
  },
);

test('an opened legacy filter whose column the view no longer offers does not block other saves', async () => {
  mockSemanticViewStructure(VIEW_ID, VIEW_NAME, 'member-id-v1');
  const onSave = jest.fn().mockResolvedValue(undefined);
  const legacy = savedSemanticFilter(
    'NATIVE_FILTER-legacy-time',
    'Legacy',
    VIEW_ID,
    DatasourceType.SemanticView,
    'status',
  );
  // A type with no required column, so only the version rule could block it;
  // its saved column has no field in the form, as a dropped column has none.
  legacy.filterType = 'filter_timegrain';
  const current = savedOnView('NATIVE_FILTER-current-2', 'member-id-v1');
  current.name = 'Current';
  renderModal(
    stateFor(
      dashboardDatasources(semanticViewEntry(VIEW_ID)),
      [`${VIEW_ID}__semantic_view`],
      [legacy, current],
    ),
    { ...props, onSave, createNewOnOpen: false, initialFilterId: legacy.id },
  );
  await screen.findByRole('button', { name: 'Start field selection' });
  expect(screen.queryByText(SAVE_BLOCKED_TEXT)).not.toBeInTheDocument();
  await userEvent.click(
    within(screen.getByTestId('filter-title-container')).getByText('Current'),
  );
  await saveAndCapture(onSave, 'Current renamed');
  expect(onSave).toHaveBeenCalledTimes(1);
});

test('an untouched legacy select filter whose column the view no longer offers is not blocked for its version', async () => {
  mockSemanticViewStructure(VIEW_ID, VIEW_NAME, 'member-id-v1');
  const legacy = savedSemanticFilter(
    'NATIVE_FILTER-legacy-missing',
    'Legacy',
    VIEW_ID,
    DatasourceType.SemanticView,
    'status',
  );
  renderModal(
    stateFor(
      dashboardDatasources(semanticViewEntry(VIEW_ID)),
      [`${VIEW_ID}__semantic_view`],
      [legacy],
    ),
    { ...props, createNewOnOpen: false },
  );
  await screen.findByRole('button', { name: 'Start field selection' });
  await openColumnOptions();
  // Wait until the column select has dropped the missing column.
  await waitFor(() => expect(selectedColumn()).toBeNull());
  expect(screen.queryByText(SAVE_BLOCKED_TEXT)).not.toBeInTheDocument();
});

test('a legacy filter whose column changed stays blocked after remove and restore', async () => {
  mockSemanticViewStructure(VIEW_ID, VIEW_NAME, 'member-id-v1');
  const onSave = jest.fn().mockResolvedValue(undefined);
  renderModal(
    stateFor(
      dashboardDatasources(semanticViewEntry(VIEW_ID)),
      [`${VIEW_ID}__semantic_view`],
      [savedOnView('NATIVE_FILTER-remove-restore')],
    ),
    { ...props, onSave, createNewOnOpen: false },
  );
  await screen.findByRole('button', { name: 'Start field selection' });
  await openColumnOptions();
  await pickOpenOption('Orders.amount');
  expect(await screen.findByText(SAVE_BLOCKED_TEXT)).toBeInTheDocument();
  const [firstTab] = within(
    screen.getByTestId('filter-title-container'),
  ).getAllByRole('tab');
  await userEvent.click(
    within(firstTab).getByRole('button', { name: /remove filter/i }),
  );
  await userEvent.click(await screen.findByTestId('restore-filter-button'));
  // The restored form remounts its fields, but the chosen column still differs.
  expect(await screen.findByText(SAVE_BLOCKED_TEXT)).toBeInTheDocument();
  await userEvent.click(saveButton());
  await waitFor(() => expect(saveButton()).toBeDisabled());
  expect(onSave).not.toHaveBeenCalled();
});

test('a legacy filter whose type changed cannot save before Start', async () => {
  mockSemanticViewStructure(VIEW_ID, VIEW_NAME, 'member-id-v1');
  const onSave = jest.fn().mockResolvedValue(undefined);
  renderModal(
    stateFor(
      dashboardDatasources(semanticViewEntry(VIEW_ID)),
      [`${VIEW_ID}__semantic_view`],
      [savedOnView('NATIVE_FILTER-type-change')],
    ),
    { ...props, onSave, createNewOnOpen: false },
  );
  await screen.findByRole('button', { name: 'Start field selection' });
  expect(screen.queryByText(SAVE_BLOCKED_TEXT)).not.toBeInTheDocument();
  // The type change clears the column, so the column rule cannot catch it.
  await selectFilterType(/^value$/i, /^time column$/i);
  expect(await screen.findByText(SAVE_BLOCKED_TEXT)).toBeInTheDocument();
  await userEvent.click(saveButton());
  await waitFor(() => expect(saveButton()).toBeDisabled());
  expect(onSave).not.toHaveBeenCalled();
});

test('a current-version saved semantic filter saves after its column changes', async () => {
  mockSemanticViewStructure(VIEW_ID, VIEW_NAME, 'member-id-v1');
  const onSave = jest.fn().mockResolvedValue(undefined);
  renderModal(
    stateFor(
      dashboardDatasources(semanticViewEntry(VIEW_ID)),
      [`${VIEW_ID}__semantic_view`],
      [savedOnView('NATIVE_FILTER-current', 'member-id-v1')],
    ),
    { ...props, onSave, createNewOnOpen: false },
  );
  await openColumnOptions();
  await pickOpenOption('Orders.amount');
  expect(
    screen.queryByText('Choose current semantic filter fields'),
  ).not.toBeInTheDocument();
  const { filterChanges } = await saveAndCapture(onSave);
  expect(filterChanges.modified[0].targets[0]).toEqual({
    datasetId: VIEW_ID,
    datasourceType: DatasourceType.SemanticView,
    column: { name: 'Orders.amount' },
    semantic_selection_version: 'member-id-v1',
  });
});

test('an untouched legacy filter does not block saving an edit to another filter', async () => {
  mockSemanticViewStructure(VIEW_ID, VIEW_NAME, 'member-id-v1');
  const onSave = jest.fn().mockResolvedValue(undefined);
  const current = savedOnView('NATIVE_FILTER-current', 'member-id-v1');
  current.name = 'Current';
  const legacy = savedOnView('NATIVE_FILTER-legacy');
  legacy.name = 'Legacy';
  renderModal(
    stateFor(
      dashboardDatasources(semanticViewEntry(VIEW_ID)),
      [`${VIEW_ID}__semantic_view`],
      [legacy, current],
    ),
    {
      ...props,
      onSave,
      createNewOnOpen: false,
      initialFilterId: legacy.id,
    },
  );
  // The legacy filter is opened (and so mounted) first.
  await screen.findByRole('button', { name: 'Start field selection' });
  await userEvent.click(
    within(screen.getByTestId('filter-title-container')).getByText('Current'),
  );
  const { filterChanges } = await saveAndCapture(onSave, 'Current renamed');
  expect(onSave).toHaveBeenCalledTimes(1);
  expect(
    filterChanges.modified.find((filter: Filter) => filter.id === legacy.id)
      ?.targets[0].semantic_selection_version,
  ).toBeUndefined();
});

test('Start re-enables Save for a re-pointed control with no column', async () => {
  mockSemanticViewStructure(VIEW_ID, VIEW_NAME, 'member-id-v1');
  const onSave = jest.fn().mockResolvedValue(undefined);
  const timeGrain: Filter = {
    ...savedSemanticFilter(
      'NATIVE_FILTER-grain',
      'Grain',
      7,
      DatasourceType.Table,
      'unused',
    ),
    filterType: 'filter_timegrain',
    targets: [{ datasetId: 7, datasourceType: DatasourceType.Table }],
  };
  renderModal(mixedState([timeGrain]), {
    ...props,
    onSave,
    createNewOnOpen: false,
  });
  await chooseDatasource(VIEW_NAME);
  expect(await screen.findByText(SAVE_BLOCKED_TEXT)).toBeInTheDocument();
  await userEvent.click(saveButton());
  await waitFor(() => expect(saveButton()).toBeDisabled());
  await userEvent.click(
    screen.getByRole('button', { name: 'Start field selection' }),
  );
  // No other edit is needed: there is no column to choose.
  await waitFor(() => expect(saveButton()).toBeEnabled());
  await userEvent.click(saveButton());
  await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
  expect(onSave.mock.calls[0][0].filterChanges.modified[0].targets[0]).toEqual({
    datasetId: VIEW_ID,
    datasourceType: DatasourceType.SemanticView,
    semantic_selection_version: 'member-id-v1',
  });
});

test('a current-version filter moved away and back cannot save without Start', async () => {
  mockSemanticViewStructure(VIEW_ID, VIEW_NAME, 'member-id-v1');
  const onSave = jest.fn().mockResolvedValue(undefined);
  renderModal(
    mixedState([savedOnView('NATIVE_FILTER-round-trip', 'member-id-v1')]),
    { ...props, onSave, createNewOnOpen: false },
  );
  await waitForDatasourceRequest(VIEW_ID);
  await chooseDatasource('sql_orders');
  expect(
    await within(await findDatasourceField()).findByText('sql_orders'),
  ).toBeInTheDocument();
  await chooseDatasource(VIEW_NAME);
  await openColumnOptions();
  await pickOpenOption('Orders.status');
  // The original binding and column, but the saved version was cleared on the
  // way, along with what it certified.
  expect(await screen.findByText(SAVE_BLOCKED_TEXT)).toBeInTheDocument();
  await userEvent.click(saveButton());
  await waitFor(() => expect(saveButton()).toBeDisabled());
  expect(onSave).not.toHaveBeenCalled();
});

test('a re-pointed control cannot save while the view structure is loading', async () => {
  let releaseStructure: () => void = () => {};
  const pending = new Promise<void>(resolve => {
    releaseStructure = resolve;
  });
  fetchMock.get(structureRoute(VIEW_ID), () =>
    pending.then(() => ({
      result: {
        name: VIEW_NAME,
        semantic_selection_version: 'member-id-v1',
        dimensions: semanticViewDimensions,
        metrics: [],
      },
    })),
  );
  const onSave = jest.fn().mockResolvedValue(undefined);
  const timeGrain: Filter = {
    ...savedSemanticFilter(
      'NATIVE_FILTER-grain-pending',
      'Grain',
      7,
      DatasourceType.Table,
      'unused',
    ),
    filterType: 'filter_timegrain',
    targets: [{ datasetId: 7, datasourceType: DatasourceType.Table }],
  };
  renderModal(mixedState([timeGrain]), {
    ...props,
    onSave,
    createNewOnOpen: false,
  });
  await chooseDatasource(VIEW_NAME);
  await waitForDatasourceRequest(VIEW_ID);
  await userEvent.click(saveButton());
  await waitFor(() => expect(saveButton()).toBeDisabled());
  expect(onSave).not.toHaveBeenCalled();
  act(() => releaseStructure());
  await userEvent.click(
    await screen.findByRole('button', { name: 'Start field selection' }),
  );
  await waitFor(() => expect(saveButton()).toBeEnabled());
  await userEvent.click(saveButton());
  await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
  expect(
    onSave.mock.calls[0][0].filterChanges.modified[0].targets[0]
      .semantic_selection_version,
  ).toBe('member-id-v1');
});

test('two blocked controls re-enable Save when their shared structure load completes', async () => {
  let releaseStructure: () => void = () => {};
  const pending = new Promise<void>(resolve => {
    releaseStructure = resolve;
  });
  // An unversioned view: once loaded, nothing needs reselection.
  fetchMock.get(structureRoute(VIEW_ID), () =>
    pending.then(() => ({
      result: {
        name: VIEW_NAME,
        semantic_selection_version: null,
        dimensions: semanticViewDimensions,
        metrics: [],
      },
    })),
  );
  const onSave = jest.fn().mockResolvedValue(undefined);
  const grain = (id: string, name: string): Filter => ({
    ...savedSemanticFilter(id, name, 7, DatasourceType.Table, 'unused'),
    filterType: 'filter_timegrain',
    targets: [{ datasetId: 7, datasourceType: DatasourceType.Table }],
  });
  const first = grain('NATIVE_FILTER-grain-a', 'Grain A');
  const second = grain('NATIVE_FILTER-grain-b', 'Grain B');
  renderModal(mixedState([first, second]), {
    ...props,
    onSave,
    createNewOnOpen: false,
    initialFilterId: first.id,
  });
  await chooseDatasource(VIEW_NAME);
  await userEvent.click(
    within(screen.getByTestId('filter-title-container')).getByText('Grain B'),
  );
  // Both forms stay mounted; the second datasource field belongs to Grain B.
  const fields = await screen.findAllByTestId(
    'filters-config-modal__datasource-input',
  );
  await userEvent.click(
    within(fields[1]).getByRole('combobox', { name: /^datasource/i }),
  );
  await pickOpenOption(VIEW_NAME);
  await waitForDatasourceRequest(VIEW_ID);
  await userEvent.click(saveButton());
  await waitFor(() => expect(saveButton()).toBeDisabled());
  expect(onSave).not.toHaveBeenCalled();
  act(() => releaseStructure());
  // No further edit: both blocks lift together and Save must come back.
  await waitFor(() => expect(saveButton()).toBeEnabled());
  await userEvent.click(saveButton());
  await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
});

test('Start restores plugin checkbox defaults instead of blanking them', async () => {
  mockSemanticViewStructure(VIEW_ID, VIEW_NAME, 'member-id-v1');
  const legacy = savedOnView('NATIVE_FILTER-checkbox');
  legacy.controlValues = { multiSelect: false, enableEmptyFilter: true };
  renderModal(
    stateFor(
      dashboardDatasources(semanticViewEntry(VIEW_ID)),
      [`${VIEW_ID}__semantic_view`],
      [legacy],
    ),
    { ...props, createNewOnOpen: false },
  );
  const multiSelect = () =>
    screen.getByRole('checkbox', { name: /^can select multiple values/i });
  const required = () =>
    screen.getByRole('checkbox', { name: /^filter value is required/i });
  await userEvent.click(
    await screen.findByRole('button', { name: 'Start field selection' }),
  );
  expect(multiSelect()).toBeChecked();
  expect(required()).not.toBeChecked();
  expect(screen.getByText('Exact match (IN)')).toBeInTheDocument();
});

test('a mixed dashboard defaults to a most-used semantic view by its type', async () => {
  forbidDatasetRequests(VIEW_ID);
  mockSemanticViewStructure(VIEW_ID);
  const sqlRequests = allowDatasetRequests(7);

  renderModal(
    stateFor(
      dashboardDatasources(sqlDatasetEntry(7), semanticViewEntry(VIEW_ID)),
      ['7__table', `${VIEW_ID}__semantic_view`, `${VIEW_ID}__semantic_view`],
    ),
  );

  await waitForDatasourceRequest(VIEW_ID);
  expect(
    await within(await findDatasourceField()).findByText(VIEW_NAME),
  ).toBeInTheDocument();
  expect(forbiddenRequests).toEqual([]);
  expect(sqlRequests).toEqual([]);
});

test('a mixed dashboard defaults to a most-used SQL dataset with unchanged requests', async () => {
  mockSemanticViewStructure(VIEW_ID);
  const sqlRequests = allowDatasetRequests(7);

  renderModal(
    stateFor(
      dashboardDatasources(sqlDatasetEntry(7), semanticViewEntry(VIEW_ID)),
      ['7__table', '7__table', `${VIEW_ID}__semantic_view`],
    ),
  );

  expect(
    await within(await findDatasourceField()).findByText('sql_orders'),
  ).toBeInTheDocument();
  await openColumnOptions();
  expect(await screen.findByText('sql_only_column')).toBeInTheDocument();
  expect(sqlRequests).toEqual(
    expect.arrayContaining([
      `http://localhost/api/v1/dataset/7${SQL_DETAILS_PROJECTION}`,
      `http://localhost/api/v1/dataset/7${SQL_COLUMNS_PROJECTION}`,
    ]),
  );
  expect(fetchMock.callHistory.called(structureRoute(VIEW_ID))).toBe(false);
});

const sharedIdState = (sqlCharts: number, semanticCharts: number) =>
  stateFor(
    dashboardDatasources(sqlDatasetEntry(VIEW_ID), semanticViewEntry(VIEW_ID)),
    [
      ...Array(sqlCharts).fill(`${VIEW_ID}__table`),
      ...Array(semanticCharts).fill(`${VIEW_ID}__semantic_view`),
    ],
  );

test('when dataset 2 and semantic view 2 share a dashboard, a most-used semantic view is the default', async () => {
  mockSemanticViewStructure(VIEW_ID);
  const sqlRequests = allowDatasetRequests(VIEW_ID);
  const onSave = jest.fn().mockResolvedValue(undefined);

  renderModal(sharedIdState(1, 2), { ...props, onSave });

  expect(
    await within(await findDatasourceField()).findByText(VIEW_NAME),
  ).toBeInTheDocument();
  await openColumnOptions();
  await pickOpenOption('Orders.status');
  expect(sqlRequests).toEqual([]);

  const { filterChanges } = await saveAndCapture(onSave);
  expect(filterChanges.modified[0].targets[0]).toEqual(
    expect.objectContaining({
      datasetId: VIEW_ID,
      datasourceType: DatasourceType.SemanticView,
    }),
  );
});

test('when dataset 2 and semantic view 2 share a dashboard, a most-used SQL dataset is the default', async () => {
  mockSemanticViewStructure(VIEW_ID);
  allowDatasetRequests(VIEW_ID);
  const onSave = jest.fn().mockResolvedValue(undefined);

  renderModal(sharedIdState(2, 1), { ...props, onSave });

  expect(
    await within(await findDatasourceField()).findByText('sql_orders'),
  ).toBeInTheDocument();
  await openColumnOptions();
  await pickOpenOption('sql_only_column');
  expect(fetchMock.callHistory.called(structureRoute(VIEW_ID))).toBe(false);

  const { filterChanges } = await saveAndCapture(onSave);
  expect(filterChanges.modified[0].targets[0]).toEqual(
    expect.objectContaining({
      datasetId: VIEW_ID,
      datasourceType: DatasourceType.Table,
    }),
  );
});

test('the initial scope of a semantic-view filter excludes charts on the same-id SQL dataset', async () => {
  mockSemanticViewStructure(VIEW_ID);
  allowDatasetRequests(VIEW_ID);
  const onSave = jest.fn().mockResolvedValue(undefined);
  // Charts 100 and 101 use semantic view 2; chart 102 uses SQL dataset 2.
  renderModal(
    stateFor(
      dashboardDatasources(
        sqlDatasetEntry(VIEW_ID),
        semanticViewEntry(VIEW_ID),
      ),
      [
        `${VIEW_ID}__semantic_view`,
        `${VIEW_ID}__semantic_view`,
        `${VIEW_ID}__table`,
      ],
    ),
    { ...props, onSave },
  );

  await waitForDatasourceRequest(VIEW_ID);
  await openColumnOptions();
  await userEvent.click(await screen.findByText('Orders.status'));

  const { filterChanges } = await saveAndCapture(onSave);
  const [saved] = filterChanges.modified;
  expect(saved.scope.excluded).toEqual([102]);
});

test('a SQL-only dashboard requests the dataset exactly as before', async () => {
  const sqlRequests = allowDatasetRequests(7);

  renderModal(stateFor(dashboardDatasources(sqlDatasetEntry(7)), ['7__table']));

  expect(
    await within(await findDatasourceField()).findByText('sql_orders'),
  ).toBeInTheDocument();
  await openColumnOptions();
  expect(await screen.findByText('sql_only_column')).toBeInTheDocument();
  expect([...new Set(sqlRequests)].sort()).toEqual(
    [
      `http://localhost/api/v1/dataset/7${SQL_COLUMNS_PROJECTION}`,
      `http://localhost/api/v1/dataset/7${SQL_DETAILS_PROJECTION}`,
    ].sort(),
  );
  expect(
    fetchMock.callHistory
      .calls()
      .some(({ url }) => url.includes('/api/v1/semantic_view/')),
  ).toBe(false);
});

/** Waits for a failed load to settle into the unbound, usable state. */
const expectUnboundDatasourceSelect = async (store: Store) => {
  await waitFor(() => expect(dangerToasts(store)).toHaveLength(1));
  const field = await findDatasourceField();
  expect(
    within(field).getByRole('combobox', { name: /^datasource$/i }),
  ).toBeEnabled();
  expect(screen.queryByTestId('loading-indicator')).not.toBeInTheDocument();
  return field;
};

test.each([403, 422])(
  'a failed semantic view load (%s) leaves an empty, usable datasource select',
  async status => {
    forbidDatasetRequests(VIEW_ID);
    fetchMock.get(structureRoute(VIEW_ID), {
      status,
      body: { message: 'Semantic view unavailable' },
    });

    const { store } = renderModal(semanticOnlyState());

    const field = await expectUnboundDatasourceSelect(store);
    expect(within(field).queryByText(VIEW_NAME)).not.toBeInTheDocument();
    // The column select is rendered but unbound: it makes no request of its
    // own, so the failure surfaces once.
    expect(fetchMock.callHistory.calls(structureRoute(VIEW_ID))).toHaveLength(
      1,
    );
    expect(forbiddenRequests).toEqual([]);
  },
);

test('a failed SQL dataset load leaves an empty, usable datasource select', async () => {
  const urls: string[] = [];
  fetchMock.get('glob:*/api/v1/dataset/7?*', ({ url }: { url: string }) => {
    urls.push(url);
    return 404;
  });

  const { store } = renderModal(
    stateFor(dashboardDatasources(sqlDatasetEntry(7)), ['7__table']),
  );

  const field = await expectUnboundDatasourceSelect(store);
  expect(within(field).queryByText('sql_orders')).not.toBeInTheDocument();
  // The details and column requests start together; once the load fails the
  // datasource is unbound, so neither is retried.
  expect([...urls].sort()).toEqual(
    [
      `http://localhost/api/v1/dataset/7${SQL_COLUMNS_PROJECTION}`,
      `http://localhost/api/v1/dataset/7${SQL_DETAILS_PROJECTION}`,
    ].sort(),
  );
});

test('switching between a same-id dataset and semantic view reloads columns by type', async () => {
  mockSemanticViewStructure(VIEW_ID, VIEW_NAME, 'member-id-v1');
  const sqlRequests = allowDatasetRequests(VIEW_ID);
  fetchMock.removeRoute('datasource-list');
  mockCombinedDatasourceList([
    sqlListItem(VIEW_ID),
    { id: VIEW_ID, table_name: VIEW_NAME, kind: 'semantic_view' },
  ]);

  renderModal(
    stateFor(
      dashboardDatasources(
        sqlDatasetEntry(VIEW_ID),
        semanticViewEntry(VIEW_ID),
      ),
      [
        `${VIEW_ID}__table`,
        `${VIEW_ID}__semantic_view`,
        `${VIEW_ID}__semantic_view`,
      ],
    ),
  );

  await waitForDatasourceRequest(VIEW_ID);
  await openColumnOptions();
  await pickOpenOption('Orders.status');
  expect(sqlRequests).toEqual([]);

  expect(selectedColumn()).toBe('Orders.status');

  await chooseDatasource('sql_orders');
  await waitFor(() => expect(sqlRequests.length).toBeGreaterThan(0));
  expect(selectedColumn()).toBeNull();
  await openColumnOptions();
  await waitFor(() =>
    expect(within(openDropdown()).getByText('sql_only_column')).toBeVisible(),
  );
  expect(
    within(openDropdown()).queryByText('Orders.amount'),
  ).not.toBeInTheDocument();

  await chooseDatasource(VIEW_NAME);
  await waitFor(() => expect(selectedColumn()).toBeNull());
  await openColumnOptions();
  await waitFor(() =>
    expect(within(openDropdown()).getByText('Orders.status')).toBeVisible(),
  );
  expect(
    within(openDropdown()).queryByText('sql_only_column'),
  ).not.toBeInTheDocument();
  expect(
    screen.queryByText('Choose current semantic filter fields'),
  ).not.toBeInTheDocument();
});

test('the time range pre-filter follows the bound semantic view, not a same-id dataset', async () => {
  mockSemanticViewStructure(VIEW_ID);
  allowDatasetRequests(VIEW_ID);
  // Listed first, with no temporal column: an id-only lookup would find it.
  const sqlWithoutTime = {
    ...sqlDatasetEntry(VIEW_ID),
    column_types: [GenericDataType.String],
  };

  renderModal(
    stateFor(dashboardDatasources(sqlWithoutTime, semanticViewEntry(VIEW_ID)), [
      `${VIEW_ID}__semantic_view`,
      `${VIEW_ID}__semantic_view`,
    ]),
  );

  expect(
    await within(await findDatasourceField()).findByText(VIEW_NAME),
  ).toBeInTheDocument();
  await userEvent.click(
    screen.getByRole('checkbox', { name: /^pre-filter available values/i }),
  );
  expect(await screen.findByText(/^time range$/i)).toBeInTheDocument();
});

test('saving an edited semantic-view filter on a mixed dashboard keeps every target', async () => {
  mockSemanticViewStructure(VIEW_ID);
  allowDatasetRequests(VIEW_ID);
  const onSave = jest.fn().mockResolvedValue(undefined);
  const semanticFilter = savedSemanticFilter(
    'NATIVE_FILTER-semantic',
    'Status',
    VIEW_ID,
    DatasourceType.SemanticView,
    'Orders.status',
  );
  const sqlFilter = savedSemanticFilter(
    'NATIVE_FILTER-sql',
    'SQL column',
    VIEW_ID,
    DatasourceType.Table,
    'sql_only_column',
  );

  renderModal(
    stateFor(
      dashboardDatasources(
        sqlDatasetEntry(VIEW_ID),
        semanticViewEntry(VIEW_ID),
      ),
      [`${VIEW_ID}__table`, `${VIEW_ID}__semantic_view`],
      [semanticFilter, sqlFilter],
    ),
    { ...props, onSave, createNewOnOpen: false },
  );

  await waitForDatasourceRequest(VIEW_ID);
  expect(
    await within(await findDatasourceField()).findByText(VIEW_NAME),
  ).toBeInTheDocument();
  const { filterChanges } = await saveAndCapture(onSave, 'Order status');
  expect(filterChanges.modified).toHaveLength(1);
  expect(filterChanges.modified[0].targets).toEqual(semanticFilter.targets);
  expect(filterChanges.deleted).toEqual([]);
});

test('after a failed semantic view load the editor can pick a working datasource', async () => {
  forbidDatasetRequests(VIEW_ID);
  fetchMock.get(structureRoute(VIEW_ID), {
    status: 403,
    body: { message: 'Forbidden semantic view' },
  });
  const sqlRequests = allowDatasetRequests(7);
  fetchMock.removeRoute('datasource-list');
  mockCombinedDatasourceList([
    sqlListItem(7),
    { id: VIEW_ID, table_name: VIEW_NAME, kind: 'semantic_view' },
  ]);

  renderModal(semanticOnlyState());

  await chooseDatasource('sql_orders');
  await waitFor(() => expect(sqlRequests.length).toBeGreaterThan(0));
  await openColumnOptions();
  expect(await screen.findByText('sql_only_column')).toBeInTheDocument();
  expect(forbiddenRequests).toEqual([]);
});

test('choosing a datasource whose load failed retries it', async () => {
  forbidDatasetRequests(VIEW_ID);
  fetchMock.get(structureRoute(VIEW_ID), {
    status: 403,
    body: { message: 'Forbidden semantic view' },
  });

  renderModal(semanticOnlyState());
  await findDatasourceField();
  expect(fetchMock.callHistory.calls(structureRoute(VIEW_ID))).toHaveLength(1);

  await chooseDatasource(VIEW_NAME);
  await waitFor(() =>
    expect(fetchMock.callHistory.calls(structureRoute(VIEW_ID))).toHaveLength(
      2,
    ),
  );
  expect(forbiddenRequests).toEqual([]);
});

test('a semantic-view default stays typed when dashboard datasources load after the modal opens', async () => {
  forbidDatasetRequests(VIEW_ID);
  mockSemanticViewStructure(VIEW_ID);
  const onSave = jest.fn().mockResolvedValue(undefined);
  const late = semanticOnlyState();

  const { store } = renderModal(
    { ...late, datasources: {} },
    { ...props, onSave },
  );
  // The dashboard dispatches its datasources separately from the charts.
  store.dispatch(
    setDatasources(Object.values(late.datasources) as unknown as Datasource[]),
  );

  await waitForDatasourceRequest(VIEW_ID);
  await openColumnOptions();
  await pickOpenOption('Orders.status');
  const { filterChanges } = await saveAndCapture(onSave);

  expect(filterChanges.modified[0].targets[0]).toEqual(
    expect.objectContaining({
      datasetId: VIEW_ID,
      datasourceType: DatasourceType.SemanticView,
    }),
  );
  expect(forbiddenRequests).toEqual([]);
});

test('the default-value query keeps the semantic view type when datasources load late', async () => {
  forbidDatasetRequests(VIEW_ID);
  mockSemanticViewStructure(VIEW_ID);
  const late = semanticOnlyState();

  const { store } = renderModal({ ...late, datasources: {} });
  store.dispatch(
    setDatasources(Object.values(late.datasources) as unknown as Datasource[]),
  );
  await waitForDatasourceRequest(VIEW_ID);
  await openColumnOptions();
  await pickOpenOption('Orders.status');
  await userEvent.click(
    screen.getByRole('checkbox', { name: /^filter has default value$/i }),
  );

  await waitFor(() => expect(chartDataDatasources().length).toBeGreaterThan(0));
  chartDataDatasources().forEach(datasource =>
    expect(datasource).toEqual({
      id: VIEW_ID,
      type: DatasourceType.SemanticView,
    }),
  );
  expect(forbiddenRequests).toEqual([]);
});

test('the default-value query targets the default semantic view', async () => {
  forbidDatasetRequests(VIEW_ID);
  mockSemanticViewStructure(VIEW_ID);

  renderModal(semanticOnlyState());
  await waitForDatasourceRequest(VIEW_ID);
  await openColumnOptions();
  await pickOpenOption('Orders.status');
  await userEvent.click(
    screen.getByRole('checkbox', { name: /^filter has default value$/i }),
  );

  await waitFor(() => expect(chartDataDatasources().length).toBeGreaterThan(0));
  chartDataDatasources().forEach(datasource =>
    expect(datasource).toEqual({
      id: VIEW_ID,
      type: DatasourceType.SemanticView,
    }),
  );
  expect(forbiddenRequests).toEqual([]);
});

test('a slow semantic view response cannot describe a datasource chosen after it', async () => {
  let releaseStructure: () => void = () => {};
  const structureHeld = new Promise<void>(resolve => {
    releaseStructure = resolve;
  });
  fetchMock.get(structureRoute(VIEW_ID), () =>
    structureHeld.then(() => ({
      result: {
        name: VIEW_NAME,
        semantic_selection_version: 'member-id-v1',
        dimensions: semanticViewDimensions,
        metrics: [],
      },
    })),
  );
  allowDatasetRequests(7);
  fetchMock.removeRoute('datasource-list');
  mockCombinedDatasourceList([
    sqlListItem(7),
    { id: VIEW_ID, table_name: VIEW_NAME, kind: 'semantic_view' },
  ]);

  const onSave = jest.fn().mockResolvedValue(undefined);
  renderModal(
    stateFor(
      dashboardDatasources(sqlDatasetEntry(7), semanticViewEntry(VIEW_ID)),
      ['7__table', '7__table', `${VIEW_ID}__semantic_view`],
    ),
    { ...props, onSave },
  );
  expect(
    await within(await findDatasourceField()).findByText('sql_orders'),
  ).toBeInTheDocument();
  // The semantic view's structure is held; the editor switches back to the
  // dataset before it arrives.
  await chooseDatasource(VIEW_NAME);
  await waitForDatasourceRequest(VIEW_ID);
  await chooseDatasource('sql_orders');
  await openColumnOptions();
  await waitFor(() =>
    expect(within(openDropdown()).getByText('sql_only_column')).toBeVisible(),
  );

  releaseStructure();
  await structureHeld;
  // Give the released response time to be (wrongly) applied.
  await new Promise(resolve => setTimeout(resolve, 50));
  expect(
    screen.queryByText('Choose current semantic filter fields'),
  ).not.toBeInTheDocument();
  await pickOpenOption('sql_only_column');
  const { filterChanges } = await saveAndCapture(onSave);
  expect(filterChanges.modified[0].targets[0]).toEqual({
    datasetId: 7,
    datasourceType: DatasourceType.Table,
    column: { name: 'sql_only_column' },
  });
});

test('an explicitly chosen datasource that fails to load is cleared and can be chosen again', async () => {
  mockSemanticViewStructure(VIEW_ID);
  const urls: string[] = [];
  fetchMock.get('glob:*/api/v1/dataset/7?*', ({ url }: { url: string }) => {
    urls.push(url);
    return 500;
  });
  fetchMock.removeRoute('datasource-list');
  mockCombinedDatasourceList([
    sqlListItem(7),
    { id: VIEW_ID, table_name: VIEW_NAME, kind: 'semantic_view' },
  ]);

  const { store } = renderModal(semanticOnlyState());
  await waitForDatasourceRequest(VIEW_ID);
  await chooseDatasource('sql_orders');

  const field = await expectUnboundDatasourceSelect(store);
  expect(within(field).queryByText('sql_orders')).not.toBeInTheDocument();
  const failedRequests = urls.length;

  await chooseDatasource('sql_orders');
  // Both the details and the column request are retried, not replayed from
  // the cache.
  await waitFor(() => expect(urls.length).toBe(failedRequests * 2));
});

test('a SQL default that fails to load is retried when chosen again', async () => {
  const urls: string[] = [];
  fetchMock.get('glob:*/api/v1/dataset/7?*', ({ url }: { url: string }) => {
    urls.push(url);
    return 500;
  });
  fetchMock.removeRoute('datasource-list');
  mockCombinedDatasourceList([sqlListItem(7)]);

  const { store } = renderModal(
    stateFor(dashboardDatasources(sqlDatasetEntry(7)), ['7__table']),
  );
  await expectUnboundDatasourceSelect(store);
  const failedRequests = urls.length;

  await chooseDatasource('sql_orders');
  await waitFor(() => expect(urls.length).toBe(failedRequests * 2));
});

test('a saved filter whose datasource fails to load asks for a datasource instead of saving an empty target', async () => {
  fetchMock.get('glob:*/api/v1/dataset/7?*', 404);
  const onSave = jest.fn().mockResolvedValue(undefined);
  const sqlFilter = savedSemanticFilter(
    'NATIVE_FILTER-sql',
    'SQL column',
    7,
    DatasourceType.Table,
    'sql_only_column',
  );

  const { store } = renderModal(
    stateFor(
      dashboardDatasources(sqlDatasetEntry(7)),
      ['7__table'],
      [sqlFilter],
    ),
    { ...props, onSave, createNewOnOpen: false },
  );
  await expectUnboundDatasourceSelect(store);

  const nameInput = screen.getByRole('textbox', { name: /^filter name$/i });
  await userEvent.clear(nameInput);
  await userEvent.type(nameInput, 'Renamed');
  await waitFor(() =>
    expect(
      within(screen.getByTestId('filter-title-container')).getByText('Renamed'),
    ).toBeInTheDocument(),
  );
  await userEvent.click(screen.getByRole('button', { name: /^save$/i }));

  // Saving would otherwise write the filter with an empty target.
  expect(
    await screen.findByText('Datasource is required', {}, { timeout: 3000 }),
  ).toBeInTheDocument();
  expect(onSave).not.toHaveBeenCalled();
});

test('a failed load reports its error for a filter type without a column select', async () => {
  fetchMock.get('glob:*/api/v1/dataset/7?*', 404);
  const timeGrainFilter: Filter = {
    ...savedSemanticFilter(
      'NATIVE_FILTER-grain',
      'Grain',
      7,
      DatasourceType.Table,
      'sql_ts',
    ),
    filterType: 'filter_timegrain',
  };

  const { store } = renderModal(
    stateFor(
      dashboardDatasources(sqlDatasetEntry(7)),
      ['7__table'],
      [timeGrainFilter],
    ),
    { ...props, createNewOnOpen: false },
  );

  await expectUnboundDatasourceSelect(store);
  expect(
    screen.queryByRole('combobox', { name: 'Column select' }),
  ).not.toBeInTheDocument();
  expect(dangerToasts(store)).toHaveLength(1);
  const [toast] = dangerToasts(store);
  expect(toast.text).toEqual(expect.any(String));
  expect(toast.text).not.toBe('');
});

test.each(['before', 'after'])(
  'resolving semantic columns %s returning to the same-id SQL dataset keeps the SQL columns',
  async timing => {
    let releaseStructure: () => void = () => {};
    const held = new Promise<void>(resolve => {
      releaseStructure = resolve;
    });
    fetchMock.get(structureRoute(VIEW_ID), () =>
      held.then(() => ({
        result: {
          name: VIEW_NAME,
          semantic_selection_version: null,
          dimensions: semanticViewDimensions,
          metrics: [],
        },
      })),
    );
    allowDatasetRequests(VIEW_ID);
    fetchMock.removeRoute('datasource-list');
    mockCombinedDatasourceList([
      sqlListItem(VIEW_ID),
      { id: VIEW_ID, table_name: VIEW_NAME, kind: 'semantic_view' },
    ]);
    renderModal(sharedIdState(2, 1));
    expect(
      await within(await findDatasourceField()).findByText('sql_orders'),
    ).toBeInTheDocument();
    await chooseDatasource(VIEW_NAME);
    await waitForDatasourceRequest(VIEW_ID);
    if (timing === 'before') {
      await act(async () => {
        releaseStructure();
        await fetchMock.callHistory.flush(true);
      });
    }
    await chooseDatasource('sql_orders');
    await openColumnOptions();
    await waitFor(() =>
      expect(within(openDropdown()).getByText('sql_only_column')).toBeVisible(),
    );
    await act(async () => {
      releaseStructure();
      await fetchMock.callHistory.flush(true);
    });
    expect(
      within(openDropdown()).queryByText('Orders.status'),
    ).not.toBeInTheDocument();
    expect(within(openDropdown()).getByText('sql_only_column')).toBeVisible();
  },
);

test('switching filter type cannot let an old column picker clear the replacement selection', async () => {
  let release: () => void = () => {};
  const held = new Promise<void>(resolve => {
    release = resolve;
  });
  fetchMock.get(structureRoute(VIEW_ID), () =>
    held.then(() => ({
      result: {
        name: VIEW_NAME,
        semantic_selection_version: null,
        dimensions: semanticViewDimensions,
        metrics: [],
      },
    })),
  );
  allowDatasetRequests(VIEW_ID);
  fetchMock.removeRoute('datasource-list');
  mockCombinedDatasourceList([
    sqlListItem(VIEW_ID),
    { id: VIEW_ID, table_name: VIEW_NAME, kind: 'semantic_view' },
  ]);
  renderModal(sharedIdState(2, 1));
  expect(
    await within(await findDatasourceField()).findByText('sql_orders'),
  ).toBeInTheDocument();
  await chooseDatasource(VIEW_NAME);
  await waitForDatasourceRequest(VIEW_ID);
  await userEvent.click(screen.getByRole('combobox', { name: 'Filter type' }));
  await pickOpenOption('Time grain');
  expect(
    screen.queryByRole('combobox', { name: 'Column select' }),
  ).not.toBeInTheDocument();
  await chooseDatasource('sql_orders');
  await userEvent.click(screen.getByRole('combobox', { name: 'Filter type' }));
  await pickOpenOption('Value');
  await openColumnOptions();
  await pickOpenOption('sql_only_column');
  expect(selectedColumn()).toBe('sql_only_column');
  await act(async () => {
    release();
    await fetchMock.callHistory.flush(true);
  });
  expect(selectedColumn()).toBe('sql_only_column');
});
