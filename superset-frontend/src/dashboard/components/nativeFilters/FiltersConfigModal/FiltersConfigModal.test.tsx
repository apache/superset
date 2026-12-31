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
import { Preset, DatasourceType, Filter } from '@superset-ui/core';
import { GenericDataType } from '@apache-superset/core/common';
import fetchMock from 'fetch-mock';
import chartQueries from 'spec/fixtures/mockChartQueries';
import { dashboardLayout } from 'spec/fixtures/mockDashboardLayout';
import mockDatasource, { datasourceId, id } from 'spec/fixtures/mockDatasource';
import { buildNativeFilter } from 'spec/fixtures/mockNativeFilters';
import {
  fireEvent,
  act,
  render,
  screen,
  userEvent,
  waitFor,
  within,
} from 'spec/helpers/testing-library';
import {
  RangeFilterPlugin,
  SelectFilterPlugin,
  TimeColumnFilterPlugin,
  TimeFilterPlugin,
  TimeGrainFilterPlugin,
} from 'src/filters/components';
import FiltersConfigModal, {
  FiltersConfigModalProps,
} from './FiltersConfigModal';

class MainPreset extends Preset {
  constructor() {
    super({
      name: 'Legacy charts',
      plugins: [
        new SelectFilterPlugin().configure({ key: 'filter_select' }),
        new RangeFilterPlugin().configure({ key: 'filter_range' }),
        new TimeFilterPlugin().configure({ key: 'filter_time' }),
        new TimeColumnFilterPlugin().configure({ key: 'filter_timecolumn' }),
        new TimeGrainFilterPlugin().configure({ key: 'filter_timegrain' }),
      ],
    });
  }
}

const defaultState = () => ({
  datasources: { ...mockDatasource },
  charts: chartQueries,
  dashboardLayout: {
    present: {},
    past: [],
    future: [],
  },
});

const noTemporalColumnsState = () => {
  const state = defaultState();
  return {
    ...state,
    datasources: {
      ...state.datasources,
      [datasourceId]: {
        ...state.datasources[datasourceId],
        column_types: [0, 1],
      },
    },
  };
};

const bigIntChartDataState = () => {
  const state = defaultState();
  return {
    ...state,
    charts: {
      ...state.charts,
      999: {
        queriesResponse: [
          {
            status: 'success',
            data: [
              { name: 'Abigail', count: 228 },
              { name: 'Aaron', count: 123012930123123n },
              // Exceeds Number.MAX_SAFE_INTEGER, mirroring the BigInt values
              // that parseResponse produces for large integer columns
              { name: 'Adah', count: 9007199254740993n },
              { name: 'Adam', count: 454 },
            ],
            applied_filters: [{ column: 'name' }],
          },
        ],
      },
    },
  };
};

const datasetResult = (id: number) => ({
  description_columns: {},
  id,
  label_columns: {
    columns: 'Columns',
    table_name: 'Table Name',
  },
  result: {
    metrics: [],
    columns: ['Column A', 'state', 'country', 'product'].map(
      (column_name, index) => ({
        column_name,
        id: index + 1,
        type_generic: GenericDataType.String,
        filterable: true,
      }),
    ),
    datasource_type: DatasourceType.Table,
    table_name: 'birth_names',
    id,
  },
  show_columns: ['id', 'table_name'],
});

function setupFetchMocks() {
  fetchMock.get(`path:/api/v1/dataset/${id}`, datasetResult(id));
  // Mock dataset 1 for buildNativeFilter fixtures which use datasetId: 1
  fetchMock.get('path:/api/v1/dataset/1', datasetResult(1));
  // Mock the dataset list endpoint for the dataset selector dropdown
  // Uses `id` constant (matches mockDatasource.id) for fixture data consistency
  fetchMock.get('glob:*/api/v1/dataset/?*', {
    result: [
      {
        id,
        table_name: 'birth_names',
        database: { database_name: 'examples' },
        schema: 'public',
      },
    ],
    count: 1,
  });

  fetchMock.post('glob:*/api/v1/chart/data', {
    result: [
      {
        status: 'success',
        data: [
          { name: 'Aaron', count: 453 },
          { name: 'Abigail', count: 228 },
          { name: 'Adam', count: 454 },
        ],
        applied_filters: [{ column: 'name' }],
      },
    ],
  });
}

const FILTER_TYPE_REGEX = /^filter type$/i;
const FILTER_NAME_REGEX = /^filter name$/i;
const DATASET_REGEX = /^dataset$/i;
const COLUMN_REGEX = /^column$/i;
const VALUE_REGEX = /^value$/i;
const NUMERICAL_RANGE_REGEX = /^numerical range$/i;
const TIME_RANGE_REGEX = /^time range$/i;
const TIME_COLUMN_REGEX = /^time column$/i;
const TIME_GRAIN_REGEX = /^time grain$/i;
const FILTER_SETTINGS_REGEX = /^filter settings$/i;
const DEFAULT_VALUE_REGEX = /^filter has default value$/i;
const MULTIPLE_REGEX = /^can select multiple values$/i;
const FILTER_REQUIRED_REGEX = /^filter value is required/i;
// No trailing `$`: like the other tooltip-bearing checkboxes below, the
// accessible name includes the trailing info icon (e.g. "... other filters
// info-circle"), so an exact-end anchor would never match.
const DEPENDENCIES_REGEX = /^values are dependent on other filters/i;
const FIRST_VALUE_REGEX = /^select first filter value by default/i;
const INVERSE_SELECTION_REGEX = /^inverse selection/i;
const SEARCH_ALL_REGEX = /^dynamically search all filter values/i;
const PRE_FILTER_REGEX = /^pre-filter available values/i;
const SORT_REGEX = /^sort filter values$/i;
const SAVE_REGEX = /^save$/i;
const NAME_REQUIRED_REGEX = /^name is required$/i;
const COLUMN_REQUIRED_REGEX = /^column is required$/i;
const PRE_FILTER_REQUIRED_REGEX = /^pre-filter is required$/i;
const DEFAULT_VALUE_INVALID_REGEX = /choose.*valid value/i;
const REMOVE_FILTER_BUTTON_REGEX = /Remove filter/i;

const props: FiltersConfigModalProps = {
  isOpen: true,
  createNewOnOpen: true,
  onSave: jest.fn(),
  onCancel: jest.fn(),
};

beforeAll(() => {
  new MainPreset().register();
});

beforeEach(() => {
  setupFetchMocks();
});

afterEach(() => {
  jest.runOnlyPendingTimers();
  jest.useRealTimers();
  jest.restoreAllMocks();
  fetchMock.removeRoutes();
});

function defaultRender(
  initialState: ReturnType<typeof defaultState> = defaultState(),
  modalProps: FiltersConfigModalProps = props,
) {
  return render(<FiltersConfigModal {...modalProps} />, {
    initialState,
    useDnd: true,
    useRedux: true,
  });
}

function getCheckbox(name: RegExp) {
  return screen.getByRole('checkbox', { name });
}

function queryCheckbox(name: RegExp) {
  return screen.queryByRole('checkbox', { name });
}

function sleep(ms: number): Promise<void> {
  return new Promise(resolve => setTimeout(resolve, ms));
}

test('renders a value filter type', () => {
  defaultRender();

  expect(screen.getByText(FILTER_TYPE_REGEX)).toBeInTheDocument();
  expect(screen.getByText(FILTER_NAME_REGEX)).toBeInTheDocument();
  expect(screen.getByText(DATASET_REGEX)).toBeInTheDocument();
  expect(screen.getByText(COLUMN_REGEX)).toBeInTheDocument();

  expect(getCheckbox(DEFAULT_VALUE_REGEX)).not.toBeChecked();
  expect(getCheckbox(FILTER_REQUIRED_REGEX)).not.toBeChecked();
  expect(queryCheckbox(DEPENDENCIES_REGEX)).not.toBeInTheDocument();
  expect(getCheckbox(FIRST_VALUE_REGEX)).not.toBeChecked();
  expect(getCheckbox(INVERSE_SELECTION_REGEX)).not.toBeChecked();
  expect(getCheckbox(SEARCH_ALL_REGEX)).not.toBeChecked();
  expect(getCheckbox(PRE_FILTER_REGEX)).not.toBeChecked();
  expect(getCheckbox(SORT_REGEX)).not.toBeChecked();

  expect(getCheckbox(MULTIPLE_REGEX)).toBeChecked();
});

test('expands and collapses the modal with the button in the footer', async () => {
  defaultRender();

  await userEvent.click(screen.getByRole('button', { name: 'fullscreen' }));
  expect(
    screen.getByRole('button', { name: 'fullscreen-exit' }),
  ).toBeInTheDocument();
  expect(
    screen.queryByRole('button', { name: 'fullscreen' }),
  ).not.toBeInTheDocument();

  await userEvent.click(
    screen.getByRole('button', { name: 'fullscreen-exit' }),
  );
  expect(
    screen.getByRole('button', { name: 'fullscreen' }),
  ).toBeInTheDocument();
  expect(
    screen.queryByRole('button', { name: 'fullscreen-exit' }),
  ).not.toBeInTheDocument();
});

test('renders a numerical range filter type', async () => {
  defaultRender();

  await userEvent.click(screen.getByText(VALUE_REGEX));

  const numericalRangeOption = await screen.findByText(NUMERICAL_RANGE_REGEX);
  await userEvent.click(numericalRangeOption);

  expect(screen.getByText(FILTER_TYPE_REGEX)).toBeInTheDocument();
  expect(screen.getByText(FILTER_NAME_REGEX)).toBeInTheDocument();
  expect(screen.getByText(DATASET_REGEX)).toBeInTheDocument();
  expect(screen.getByText(COLUMN_REGEX)).toBeInTheDocument();
  expect(screen.getByText(FILTER_REQUIRED_REGEX)).toBeInTheDocument();

  expect(getCheckbox(DEFAULT_VALUE_REGEX)).not.toBeChecked();
  expect(getCheckbox(PRE_FILTER_REGEX)).not.toBeChecked();

  expect(queryCheckbox(MULTIPLE_REGEX)).not.toBeInTheDocument();
  expect(queryCheckbox(DEPENDENCIES_REGEX)).not.toBeInTheDocument();
  expect(queryCheckbox(FIRST_VALUE_REGEX)).not.toBeInTheDocument();
  expect(queryCheckbox(INVERSE_SELECTION_REGEX)).not.toBeInTheDocument();
  expect(queryCheckbox(SEARCH_ALL_REGEX)).not.toBeInTheDocument();
  expect(queryCheckbox(SORT_REGEX)).not.toBeInTheDocument();
});

test('renders a time range filter type', async () => {
  defaultRender();

  await userEvent.click(screen.getByText(VALUE_REGEX));

  const timeRangeOption = await screen.findByText(TIME_RANGE_REGEX);
  await userEvent.click(timeRangeOption);

  expect(screen.getByText(FILTER_TYPE_REGEX)).toBeInTheDocument();
  expect(screen.getByText(FILTER_NAME_REGEX)).toBeInTheDocument();
  expect(screen.queryByText(DATASET_REGEX)).not.toBeInTheDocument();
  expect(screen.queryByText(COLUMN_REGEX)).not.toBeInTheDocument();

  expect(getCheckbox(DEFAULT_VALUE_REGEX)).not.toBeChecked();
});

test('renders a time column filter type', async () => {
  defaultRender();

  await userEvent.click(screen.getByText(VALUE_REGEX));

  const timeColumnOption = await screen.findByText(TIME_COLUMN_REGEX);
  await userEvent.click(timeColumnOption);

  expect(screen.getByText(FILTER_TYPE_REGEX)).toBeInTheDocument();
  expect(screen.getByText(FILTER_NAME_REGEX)).toBeInTheDocument();
  expect(screen.getByText(DATASET_REGEX)).toBeInTheDocument();
  expect(screen.queryByText(COLUMN_REGEX)).not.toBeInTheDocument();

  expect(getCheckbox(DEFAULT_VALUE_REGEX)).not.toBeChecked();
});

test('renders a time grain filter type', async () => {
  defaultRender();

  await userEvent.click(screen.getByText(VALUE_REGEX));

  const timeGrainOption = await screen.findByText(TIME_GRAIN_REGEX);
  await userEvent.click(timeGrainOption);

  expect(screen.getByText(FILTER_TYPE_REGEX)).toBeInTheDocument();
  expect(screen.getByText(FILTER_NAME_REGEX)).toBeInTheDocument();
  expect(screen.getByText(DATASET_REGEX)).toBeInTheDocument();
  expect(screen.queryByText(COLUMN_REGEX)).not.toBeInTheDocument();

  expect(getCheckbox(DEFAULT_VALUE_REGEX)).not.toBeChecked();
});

test('render time filter types as disabled if there are no temporal columns in the dataset', async () => {
  defaultRender(noTemporalColumnsState());

  await userEvent.click(screen.getByText(VALUE_REGEX));

  const timeRange = await screen.findByText(TIME_RANGE_REGEX);
  const timeGrain = await screen.findByText(TIME_GRAIN_REGEX);
  const timeColumn = await screen.findByText(TIME_COLUMN_REGEX);
  const disabledClass = '.ant-select-item-option-disabled';

  expect(timeRange.closest(disabledClass)).toBeInTheDocument();
  expect(timeGrain.closest(disabledClass)).toBeInTheDocument();
  expect(timeColumn.closest(disabledClass)).toBeInTheDocument();
});

test('validates the name', async () => {
  defaultRender();
  await userEvent.click(screen.getByRole('button', { name: SAVE_REGEX }));
  expect(
    await screen.findByText(NAME_REQUIRED_REGEX, {}, { timeout: 3000 }),
  ).toBeInTheDocument();
});

test('validates the column', async () => {
  defaultRender();
  await userEvent.click(screen.getByRole('button', { name: SAVE_REGEX }));
  expect(
    await screen.findByText(COLUMN_REQUIRED_REGEX, {}, { timeout: 3000 }),
  ).toBeInTheDocument();
});

// This test validates the "default value" field validation.
//
// LIMITATION: Does not exercise the full dataset/column selection flow.
// With createNewOnOpen: true, the modal renders in a state where form fields
// are visible but selecting dataset/column through async selects requires
// complex setup that proved unreliable in this unit test environment.
//
// What this test covers:
// - Default value checkbox can be enabled
// - Validation error appears when default value is enabled without a value
// - The underlying validation logic (isValidFilterValue) is unit tested in utils.test.ts
//
// What would require E2E testing (tracked in issue #36964):
// - Full flow: open modal → select dataset → select column → enable default value → validate
// - This flow is better tested with Playwright where the full component lifecycle is available
//
// The core validation logic is still covered - this guards against regressions where
// the "Please choose a valid value" error fails to appear when default value is enabled.
test('validates the default value', async () => {
  defaultRender();
  // Wait for the default value checkbox to appear
  const defaultValueCheckbox = await screen.findByRole('checkbox', {
    name: DEFAULT_VALUE_REGEX,
  });
  // Verify default value error is NOT present before enabling checkbox
  expect(
    screen.queryByText(DEFAULT_VALUE_INVALID_REGEX),
  ).not.toBeInTheDocument();
  // Enable default value checkbox without setting a value
  await userEvent.click(defaultValueCheckbox);
  // Try to save - should show validation error
  await userEvent.click(screen.getByRole('button', { name: SAVE_REGEX }));
  // Verify validation error appears (actual message is "Please choose a valid value")
  expect(
    await screen.findByText(DEFAULT_VALUE_INVALID_REGEX, {}, { timeout: 3000 }),
  ).toBeInTheDocument();
}, 50000);

test('validates the pre-filter value', async () => {
  // Use real timers to avoid userEvent + fake timers compatibility issues
  defaultRender();

  await userEvent.click(screen.getByText(FILTER_SETTINGS_REGEX));
  await userEvent.click(getCheckbox(PRE_FILTER_REGEX));

  // Wait for validation error to appear
  await waitFor(
    () => {
      const errorMessages = screen.getAllByText(PRE_FILTER_REQUIRED_REGEX);
      expect(errorMessages.length).toBeGreaterThan(0);
    },
    { timeout: 10000 },
  );
}, 50000); // Slow-running test, increase timeout to 50 seconds.

test('filters are draggable', async () => {
  const nativeFilterConfig = [
    buildNativeFilter('NATIVE_FILTER-1', 'state', ['NATIVE_FILTER-2']),
    buildNativeFilter('NATIVE_FILTER-2', 'country', []),
    buildNativeFilter('NATIVE_FILTER-3', 'product', []),
  ];
  const state = {
    ...defaultState(),
    dashboardInfo: {
      metadata: {
        native_filter_configuration: nativeFilterConfig,
      },
    },
    dashboardLayout,
  };
  defaultRender(state, { ...props, createNewOnOpen: false });
  const filterContainer = screen.getByTestId('filter-title-container');
  const draggables = within(filterContainer).getAllByRole('tab');
  expect(draggables.length).toBe(3);
});

/*
  TODO
    adds a new value filter type with all fields filled
    adds a new numerical range filter type with all fields filled
    adds a new time range filter type with all fields filled
    adds a new time column filter type with all fields filled
    adds a new time grain filter type with all fields filled
    collapsible controls opens by default when it is checked
    advanced section opens by default when it has an option checked
    disables the default value when default to first item is checked
    changes the default value options when the column changes
    switches to configuration tab when validation fails
    displays cancel message when there are pending operations
    do not displays cancel message when there are no pending operations
*/

test('disables and spins Save during a request and enables retry after failure', async () => {
  let finish: () => void = () => {};
  const pending = new Promise<void>(resolve => {
    finish = resolve;
  });
  const onSave = jest.fn(async () => {
    await pending;
    throw new Error('save failed');
  });
  const state = {
    ...defaultState(),
    dashboardInfo: {
      metadata: {
        native_filter_configuration: [
          buildNativeFilter('NATIVE_FILTER-1', 'state', []),
        ],
      },
    },
    dashboardLayout,
  };
  defaultRender(state, { ...props, createNewOnOpen: false, onSave });
  fireEvent.click(
    screen
      .getByTestId('filter-title-container')
      .querySelector('[data-icon="delete"]')!,
  );
  const save = screen.getByRole('button', { name: SAVE_REGEX });
  await userEvent.click(save);
  await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
  expect(save).toBeDisabled();
  expect(save.querySelector('.ant-btn-loading-icon')).toBeInTheDocument();
  fireEvent.click(save);
  expect(onSave).toHaveBeenCalledTimes(1);
  await act(async () => {
    finish();
  });
  await waitFor(() => expect(save).toBeEnabled());
  expect(save.querySelector('.ant-btn-loading-icon')).not.toBeInTheDocument();
  await userEvent.click(save);
  await waitFor(() => expect(onSave).toHaveBeenCalledTimes(2));
});

test('deletes a filter', async () => {
  const nativeFilterConfig = [
    buildNativeFilter('NATIVE_FILTER-1', 'state', ['NATIVE_FILTER-2']),
    buildNativeFilter('NATIVE_FILTER-2', 'country', []),
    buildNativeFilter('NATIVE_FILTER-3', 'product', []),
  ];
  const state = {
    ...defaultState(),
    dashboardInfo: {
      metadata: {
        native_filter_configuration: nativeFilterConfig,
      },
    },
    dashboardLayout,
  };
  const onSave = jest.fn();

  defaultRender(state, {
    ...props,
    createNewOnOpen: false,
    onSave,
  });
  const filterContainer = screen.getByTestId('filter-title-container');
  const filterTabs = within(filterContainer).getAllByRole('tab');
  const deleteIcon = filterTabs[2].querySelector('[data-icon="delete"]');
  fireEvent.click(deleteIcon!);

  await userEvent.click(screen.getByRole('button', { name: SAVE_REGEX }));

  await waitFor(() =>
    expect(onSave).toHaveBeenCalledWith(
      expect.objectContaining({
        filterChanges: expect.objectContaining({
          deleted: expect.arrayContaining(['NATIVE_FILTER-3']),
          modified: expect.arrayContaining([]),
          reordered: expect.arrayContaining([]),
        }),
      }),
    ),
  );
}, 30000); // Increase timeout to 30 seconds for slow async operations

test('deletes a filter including dependencies', async () => {
  const nativeFilterConfig = [
    buildNativeFilter('NATIVE_FILTER-1', 'state', ['NATIVE_FILTER-2']),
    buildNativeFilter('NATIVE_FILTER-2', 'country', []),
    buildNativeFilter('NATIVE_FILTER-3', 'product', []),
  ];
  const state = {
    ...defaultState(),
    dashboardInfo: {
      metadata: {
        native_filter_configuration: nativeFilterConfig,
      },
    },
    dashboardLayout,
  };
  const onSave = jest.fn();
  defaultRender(state, {
    ...props,
    createNewOnOpen: false,
    onSave,
  });
  const filterContainer = screen.getByTestId('filter-title-container');
  const filterTabs = within(filterContainer).getAllByRole('tab');
  const deleteIcon = filterTabs[1].querySelector('[data-icon="delete"]');
  fireEvent.click(deleteIcon!);
  await userEvent.click(screen.getByRole('button', { name: SAVE_REGEX }));
  await waitFor(() =>
    expect(onSave).toHaveBeenCalledWith(
      expect.objectContaining({
        filterChanges: expect.objectContaining({
          deleted: ['NATIVE_FILTER-2'],
          modified: expect.arrayContaining([
            expect.objectContaining({
              id: 'NATIVE_FILTER-1',
            }),
          ]),
          reordered: [],
        }),
      }),
    ),
  );
}, 30000);

test('shows the dependency control on first render for a saved cascade filter', () => {
  const nativeFilterConfig = [
    buildNativeFilter('NATIVE_FILTER-1', 'state', ['NATIVE_FILTER-2']),
    buildNativeFilter('NATIVE_FILTER-2', 'country', []),
  ];
  const state = {
    ...defaultState(),
    dashboardInfo: {
      metadata: {
        native_filter_configuration: nativeFilterConfig,
      },
    },
    dashboardLayout,
  };
  defaultRender(state, { ...props, createNewOnOpen: false });

  // No interaction: the dependency control must be checked as soon as the
  // modal opens on a filter that already has a cascade parent, without
  // waiting for a rerender.
  expect(getCheckbox(DEPENDENCIES_REGEX)).toBeChecked();

  // The saved parent ("country") must render as the actual selected
  // dependency, not a "(deleted or invalid type)" placeholder. antd Select
  // renders the active selection as a span whose title attribute is the
  // picked option's label.
  expect(
    document.querySelector(
      '.ant-select-content-has-value[title="country"], .ant-select-selection-item[title="country"]',
    ),
  ).toBeInTheDocument();

  // hasAdditionalFilters has the same first-render read as
  // canDependOnOtherFilters above: the pre-filter control must also be
  // present (not merely unchecked) on the very first paint.
  expect(getCheckbox(PRE_FILTER_REGEX)).not.toBeChecked();
});

const SORTABLE_ITEM_HEIGHT = 40;
const SORTABLE_ITEM_WIDTH = 200;

test('reorders filters via keyboard (Space, ArrowDown, Space)', async () => {
  const nativeFilterConfig = [
    buildNativeFilter('NATIVE_FILTER-1', 'state', []),
    buildNativeFilter('NATIVE_FILTER-2', 'country', []),
    buildNativeFilter('NATIVE_FILTER-3', 'product', []),
  ];

  const state = {
    ...defaultState(),
    dashboardInfo: {
      metadata: {
        native_filter_configuration: nativeFilterConfig,
      },
    },
    dashboardLayout,
  };

  const onSave = jest.fn();

  const originalOffsetHeight = Object.getOwnPropertyDescriptor(
    HTMLElement.prototype,
    'offsetHeight',
  );
  const originalOffsetWidth = Object.getOwnPropertyDescriptor(
    HTMLElement.prototype,
    'offsetWidth',
  );

  Object.defineProperty(HTMLElement.prototype, 'offsetHeight', {
    configurable: true,
    get() {
      return SORTABLE_ITEM_HEIGHT;
    },
  });
  Object.defineProperty(HTMLElement.prototype, 'offsetWidth', {
    configurable: true,
    get() {
      return SORTABLE_ITEM_WIDTH;
    },
  });

  try {
    defaultRender(state, {
      ...props,
      createNewOnOpen: false,
      onSave,
    });

    const filterContainer = screen.getByTestId('filter-title-container');
    const sortableElements = filterContainer.querySelectorAll(
      '[aria-roledescription="sortable"]',
    );

    sortableElements.forEach((el, index) => {
      const sortableNode = el.parentElement;
      if (sortableNode) {
        jest.spyOn(sortableNode, 'getBoundingClientRect').mockImplementation(
          () =>
            ({
              bottom: (index + 1) * SORTABLE_ITEM_HEIGHT,
              height: SORTABLE_ITEM_HEIGHT,
              left: 0,
              right: SORTABLE_ITEM_WIDTH,
              top: index * SORTABLE_ITEM_HEIGHT,
              width: SORTABLE_ITEM_WIDTH,
              x: 0,
              y: index * SORTABLE_ITEM_HEIGHT,
              toJSON: () => ({}),
            }) as DOMRect,
        );
      }
    });

    const firstSortable = sortableElements[0] as HTMLElement;
    firstSortable.focus();

    fireEvent.keyDown(firstSortable, { code: 'Space' });
    await waitFor(() =>
      expect(firstSortable).toHaveAttribute('aria-pressed', 'true'),
    );
    // The keyboard sensor attaches its document listener on the next timer tick.
    await sleep(0);
    fireEvent.keyDown(document.activeElement ?? firstSortable, {
      code: 'ArrowDown',
    });
    await sleep(0);
    fireEvent.keyDown(document.activeElement ?? firstSortable, {
      code: 'Space',
    });

    const saveButton = screen.getByRole('button', { name: SAVE_REGEX });
    await waitFor(() => expect(saveButton).toBeEnabled());
    await userEvent.click(saveButton);

    await waitFor(
      () =>
        expect(onSave).toHaveBeenCalledWith(
          expect.objectContaining({
            filterChanges: expect.objectContaining({
              deleted: [],
              modified: [],
              reordered: [
                'NATIVE_FILTER-2',
                'NATIVE_FILTER-1',
                'NATIVE_FILTER-3',
              ],
            }),
          }),
        ),
      { timeout: 5000 },
    );
  } finally {
    if (originalOffsetHeight) {
      Object.defineProperty(
        HTMLElement.prototype,
        'offsetHeight',
        originalOffsetHeight,
      );
    }
    if (originalOffsetWidth) {
      Object.defineProperty(
        HTMLElement.prototype,
        'offsetWidth',
        originalOffsetWidth,
      );
    }
  }
}, 30000);

// eslint-disable-next-line jest/no-disabled-tests -- flaky timeout, see https://github.com/apache/superset/pull/39181
test.skip('updates sidebar title when filter name changes', async () => {
  const nativeFilterConfig = [
    buildNativeFilter('NATIVE_FILTER-1', 'state', []),
    buildNativeFilter('NATIVE_FILTER-2', 'country', []),
  ];

  const state = {
    ...defaultState(),
    dashboardInfo: {
      metadata: {
        native_filter_configuration: nativeFilterConfig,
      },
    },
    dashboardLayout,
  };

  defaultRender(state, {
    ...props,
    createNewOnOpen: false,
  });

  const filterNameInput = screen.getByRole('textbox', {
    name: FILTER_NAME_REGEX,
  });

  const filterContainer = screen.getByTestId('filter-title-container');
  const tabsBeforeChange = within(filterContainer).getAllByRole('tab');

  expect(tabsBeforeChange[0]).not.toHaveTextContent('New Filter Name');

  await userEvent.clear(filterNameInput);
  await userEvent.type(filterNameInput, 'New Filter Name');

  await waitFor(() => {
    const tabsAfterChange = within(filterContainer).getAllByRole('tab');
    expect(tabsAfterChange[0]).toHaveTextContent('New Filter Name');
  });
});

test('modifies the name of a filter', async () => {
  jest.useFakeTimers({ advanceTimers: true });

  const nativeFilterConfig = [
    buildNativeFilter('NATIVE_FILTER-1', 'state', []),
    buildNativeFilter('NATIVE_FILTER-2', 'country', []),
  ];

  const state = {
    ...defaultState(),
    dashboardInfo: {
      metadata: {
        native_filter_configuration: nativeFilterConfig,
      },
    },
    dashboardLayout,
  };

  const onSave = jest.fn();

  defaultRender(state, {
    ...props,
    createNewOnOpen: false,
    onSave,
  });

  const filterNameInput = screen.getByRole('textbox', {
    name: FILTER_NAME_REGEX,
  });

  await userEvent.clear(filterNameInput);
  await userEvent.type(filterNameInput, 'New Filter Name');

  // Flush the 500ms debounce on the filter name input.
  // Using advanceTimersByTime instead of runAllTimers to avoid infinite
  // loops caused by recursive antd animation timers.
  jest.advanceTimersByTime(1000);

  // Switch back to real timers so waitFor polling works
  jest.useRealTimers();

  await userEvent.click(screen.getByRole('button', { name: SAVE_REGEX }));

  await waitFor(() =>
    expect(onSave).toHaveBeenCalledWith(
      expect.objectContaining({
        filterChanges: expect.objectContaining({
          modified: expect.arrayContaining([
            expect.objectContaining({ name: 'New Filter Name' }),
          ]),
        }),
      }),
    ),
  );
}, 30000);

test('renders a filter with a chart containing BigInt values', async () => {
  const nativeFilterConfig = [
    buildNativeFilter('NATIVE_FILTER-1', 'state', ['NATIVE_FILTER-2']),
    buildNativeFilter('NATIVE_FILTER-2', 'country', []),
    buildNativeFilter('NATIVE_FILTER-3', 'product', []),
  ];
  const state = {
    ...bigIntChartDataState(),
    dashboardInfo: {
      metadata: {
        native_filter_configuration: nativeFilterConfig,
      },
    },
    dashboardLayout,
  };
  defaultRender(state, {
    ...props,
    createNewOnOpen: false,
  });

  expect(screen.getByText(FILTER_TYPE_REGEX)).toBeInTheDocument();
});

test('creates a new filter when a chart contains BigInt values', () => {
  // Repro for #35087: opening "Add or edit filters" on a dashboard where a
  // chart queried a BigInt column must not throw
  // "TypeError: Do not know how to serialize a BigInt"
  defaultRender(bigIntChartDataState(), props);

  expect(screen.getByText(FILTER_TYPE_REGEX)).toBeInTheDocument();
  expect(screen.getByText(FILTER_NAME_REGEX)).toBeInTheDocument();
  expect(screen.getByText(DATASET_REGEX)).toBeInTheDocument();
  expect(screen.getByText(COLUMN_REGEX)).toBeInTheDocument();
});

test('displays empty state when modal opens with no filters and createNewOnOpen is false', () => {
  defaultRender(defaultState(), { ...props, createNewOnOpen: false });

  // Check left panel empty state
  expect(
    screen.getByText('No filters or customizations created yet'),
  ).toBeInTheDocument();

  // Check right panel empty state
  expect(
    screen.getByText(
      /Manage filters and customizations to set scoping, descriptions, and limitations/,
    ),
  ).toBeInTheDocument();

  // Verify no filter form is rendered (no "Untitled" filter created)
  expect(screen.queryByText(FILTER_TYPE_REGEX)).not.toBeInTheDocument();
});

test('does not auto-create a filter when createNewOnOpen is false', () => {
  defaultRender(defaultState(), { ...props, createNewOnOpen: false });

  // The filter configuration form should not be visible
  expect(screen.queryByText(FILTER_NAME_REGEX)).not.toBeInTheDocument();
  expect(screen.queryByText(DATASET_REGEX)).not.toBeInTheDocument();
});

test('enables save button and includes updated title when editing an existing divider', async () => {
  jest.useFakeTimers({ advanceTimers: true });

  const nativeFilterDividerConfig = [
    {
      id: 'NATIVE_FILTER_DIVIDER-1',
      type: 'DIVIDER' as const,
      title: 'First Edit',
      description: '',
      scope: { rootPath: ['ROOT'], excluded: [] },
    },
  ];

  const state = {
    ...defaultState(),
    dashboardInfo: {
      metadata: {
        native_filter_configuration: nativeFilterDividerConfig,
      },
    },
    dashboardLayout,
  };

  const onSave = jest.fn();

  defaultRender(state, {
    ...props,
    createNewOnOpen: false,
    initialFilterId: 'NATIVE_FILTER_DIVIDER-1',
    onSave,
  });

  // Save button should be disabled when no changes have been made
  expect(screen.getByRole('button', { name: SAVE_REGEX })).toBeDisabled();

  // Editing the title field should mark the divider modified and enable save
  const titleInput = screen.getByRole('textbox', { name: /^title$/i });
  await userEvent.clear(titleInput);
  await userEvent.type(titleInput, 'Second Edit');

  jest.advanceTimersByTime(500);
  jest.useRealTimers();

  await waitFor(() =>
    expect(screen.getByRole('button', { name: SAVE_REGEX })).not.toBeDisabled(),
  );

  await userEvent.click(screen.getByRole('button', { name: SAVE_REGEX }));

  await waitFor(() =>
    expect(onSave).toHaveBeenCalledWith(
      expect.objectContaining({
        filterChanges: expect.objectContaining({
          modified: expect.arrayContaining([
            expect.objectContaining({
              id: 'NATIVE_FILTER_DIVIDER-1',
              title: 'Second Edit',
            }),
          ]),
        }),
      }),
    ),
  );
}, 30000);

test('enables save button and includes updated title when editing an existing chart customization divider', async () => {
  jest.useFakeTimers({ advanceTimers: true });

  const chartCustomizationDividerConfig = [
    {
      id: 'CHART_CUSTOMIZATION_DIVIDER-1',
      type: 'CHART_CUSTOMIZATION_DIVIDER' as const,
      title: 'First Edit',
      description: '',
    },
  ];

  const state = {
    ...defaultState(),
    dashboardInfo: {
      metadata: {
        chart_customization_config: chartCustomizationDividerConfig,
      },
    },
    dashboardLayout,
  };

  const onSave = jest.fn();

  defaultRender(state, {
    ...props,
    createNewOnOpen: false,
    initialFilterId: 'CHART_CUSTOMIZATION_DIVIDER-1',
    onSave,
  });

  // Save button should be disabled when no changes have been made
  expect(screen.getByRole('button', { name: SAVE_REGEX })).toBeDisabled();

  // Editing the title field should mark the divider modified and enable save
  const titleInput = screen.getByRole('textbox', { name: /^title$/i });
  await userEvent.clear(titleInput);
  await userEvent.type(titleInput, 'Second Edit');

  jest.advanceTimersByTime(500);
  jest.useRealTimers();

  await waitFor(() =>
    expect(screen.getByRole('button', { name: SAVE_REGEX })).not.toBeDisabled(),
  );

  await userEvent.click(screen.getByRole('button', { name: SAVE_REGEX }));

  await waitFor(() =>
    expect(onSave).toHaveBeenCalledWith(
      expect.objectContaining({
        customizationChanges: expect.objectContaining({
          modified: expect.arrayContaining([
            expect.objectContaining({
              id: 'CHART_CUSTOMIZATION_DIVIDER-1',
              title: 'Second Edit',
            }),
          ]),
        }),
      }),
    ),
  );
}, 30000);

test('empty state disappears when a filter is added via dropdown', async () => {
  defaultRender(defaultState(), {
    ...props,
    createNewOnOpen: false,
  });

  // Verify empty state is shown initially
  expect(
    screen.getByText('No filters or customizations created yet'),
  ).toBeInTheDocument();

  // Add a filter via the dropdown
  const dropdownButton = screen.getByTestId('new-item-dropdown-button');
  fireEvent.mouseEnter(dropdownButton);
  const addFilterMenuItem = await screen.findByRole('menuitem', {
    name: /add filter/i,
  });
  fireEvent.click(addFilterMenuItem);

  // Verify empty state is gone and filter form is shown
  await waitFor(() => {
    expect(
      screen.queryByText('No filters or customizations created yet'),
    ).not.toBeInTheDocument();
  });
  expect(screen.getByText(FILTER_TYPE_REGEX)).toBeInTheDocument();
});

test('restores a deleted filter via the "Restore filter" button', async () => {
  const nativeFilterConfig = [
    buildNativeFilter('NATIVE_FILTER-1', 'state', []),
    buildNativeFilter('NATIVE_FILTER-2', 'country', []),
  ];
  const state = {
    ...defaultState(),
    dashboardInfo: {
      metadata: { native_filter_configuration: nativeFilterConfig },
    },
    dashboardLayout,
  };

  defaultRender(state, { ...props, createNewOnOpen: false });

  const filterContainer = screen.getByTestId('filter-title-container');
  const [firstTab] = within(filterContainer).getAllByRole('tab');
  fireEvent.click(
    within(firstTab).getByRole('button', { name: REMOVE_FILTER_BUTTON_REGEX }),
  );

  expect(
    await screen.findByText(/you have removed this filter/i),
  ).toBeInTheDocument();
  const restoreButton = screen.getByTestId('restore-filter-button');
  await userEvent.click(restoreButton);

  await waitFor(() => {
    expect(
      screen.queryByText(/you have removed this filter/i),
    ).not.toBeInTheDocument();
  });
  expect(screen.getByRole('textbox', { name: FILTER_NAME_REGEX })).toHaveValue(
    'state',
  );
}, 30000);

test('undoes a filter deletion via the sidebar "Undo?" link', async () => {
  const nativeFilterConfig = [
    buildNativeFilter('NATIVE_FILTER-1', 'state', []),
    buildNativeFilter('NATIVE_FILTER-2', 'country', []),
  ];
  const state = {
    ...defaultState(),
    dashboardInfo: {
      metadata: { native_filter_configuration: nativeFilterConfig },
    },
    dashboardLayout,
  };

  defaultRender(state, { ...props, createNewOnOpen: false });

  const filterContainer = screen.getByTestId('filter-title-container');
  const [firstTab] = within(filterContainer).getAllByRole('tab');
  fireEvent.click(
    within(firstTab).getByRole('button', { name: REMOVE_FILTER_BUTTON_REGEX }),
  );

  const undoButton = await screen.findByTestId('undo-button');
  expect(undoButton).toHaveTextContent(/undo\?/i);
  await userEvent.click(undoButton);

  await waitFor(() => {
    expect(
      screen.queryByText(/you have removed this filter/i),
    ).not.toBeInTheDocument();
  });
  expect(screen.getByRole('textbox', { name: FILTER_NAME_REGEX })).toHaveValue(
    'state',
  );
}, 30000);

test('shows info tooltips beside value-filter options and reveals tooltip text on hover', async () => {
  defaultRender();

  // Upstream Cypress checked six tooltips on the value filter (nativeFilterTooltips
  // 0..5); asserting the count keeps this test honest if tooltips get added or
  // removed alongside a regression to the option list.
  const tooltipIcons = screen.getAllByLabelText(/show info tooltip/i);
  expect(tooltipIcons.length).toBeGreaterThanOrEqual(6);

  await userEvent.hover(tooltipIcons[0]);

  // role='tooltip' trips an nwsapi bug on antd's internal :only-child selectors;
  // query the portal node by class and require non-empty text content so an empty
  // tooltip render does not pass.
  await waitFor(() => {
    const tooltip = document.querySelector('.ant-tooltip-container');
    expect(tooltip).toBeInTheDocument();
    expect(tooltip?.textContent?.trim()).toBeTruthy();
  });
}, 30000);

test('numerical range filter — Range Type selector lets the user pick a display mode', async () => {
  defaultRender();

  await userEvent.click(screen.getByText(VALUE_REGEX));
  await userEvent.click(await screen.findByText(NUMERICAL_RANGE_REGEX));

  const rangeTypeCombobox = await screen.findByRole('combobox', {
    name: /range type/i,
  });

  // Default render is "Slider and range input"; asserting Slider is absent first
  // ensures the post-click assertion proves a state change rather than passing on
  // the default selection.
  expect(
    document.querySelector(
      '.ant-select-content-has-value[title="Slider"], .ant-select-selection-item[title="Slider"]',
    ),
  ).not.toBeInTheDocument();

  await userEvent.click(rangeTypeCombobox);
  const sliderOption = await screen.findByRole('option', {
    name: /^slider$/i,
  });
  await userEvent.click(sliderOption);

  // antd Select renders the active selection as a span whose title attribute is
  // the picked option's label.
  await waitFor(() => {
    expect(
      document.querySelector(
        '.ant-select-content-has-value[title="Slider"], .ant-select-selection-item[title="Slider"]',
      ),
    ).toBeInTheDocument();
  });
}, 30000);

test('toggles "Filter has default value" to show and hide the Default Value control', async () => {
  defaultRender();

  const defaultValueCheckbox = getCheckbox(DEFAULT_VALUE_REGEX);
  expect(defaultValueCheckbox).not.toBeChecked();
  expect(screen.queryByText(/^default value$/i)).not.toBeInTheDocument();

  await userEvent.click(defaultValueCheckbox);

  expect(defaultValueCheckbox).toBeChecked();
  expect(await screen.findByText(/^default value$/i)).toBeInTheDocument();

  await userEvent.click(defaultValueCheckbox);

  expect(defaultValueCheckbox).not.toBeChecked();
  await waitFor(() => {
    expect(screen.queryByText(/^default value$/i)).not.toBeInTheDocument();
  });
});

test('semantic range defaults use manual inputs without a chart-data bounds request', async () => {
  fetchMock.clearHistory();
  fetchMock.get('glob:*/api/v1/semantic_view/988/structure', {
    result: {
      name: 'Orders',
      dimensions: [{ name: 'Orders.age', type: 'number' }],
      metrics: [],
    },
  });
  const filter = {
    ...buildNativeFilter('NATIVE_FILTER-range', 'Age', []),
    filterType: 'filter_range',
    targets: [
      {
        datasetId: 988,
        datasourceType: DatasourceType.SemanticView,
        column: { name: 'Orders.age' },
      },
    ],
    controlValues: { enableSingleValue: undefined },
    defaultDataMask: { filterState: { value: [18, 65] }, extraFormData: {} },
  };
  const state = {
    ...defaultState(),
    dashboardInfo: { metadata: { native_filter_configuration: [filter] } },
    dashboardLayout,
  };
  defaultRender(state, { ...props, createNewOnOpen: false });
  expect(
    await screen.findByRole('spinbutton', { name: 'Minimum value' }),
  ).toHaveValue('18');
  expect(screen.getByRole('spinbutton', { name: 'Maximum value' })).toHaveValue(
    '65',
  );
  expect(screen.queryByRole('slider')).not.toBeInTheDocument();
  expect(fetchMock.callHistory.calls('glob:*/api/v1/chart/data')).toHaveLength(
    0,
  );
}, 30000);

test.each([undefined, 'old-member-format'])(
  'semantic filter reset from %s requires reselection and survives save and reopen',
  async version => {
    fetchMock.get('glob:*/api/v1/semantic_view/987/structure', {
      result: {
        name: 'Orders',
        semantic_selection_version: 'cube-member-id-v1',
        dimensions: [{ name: 'Orders.status', type: 'string' }],
        metrics: [],
      },
    });
    const filter = {
      ...buildNativeFilter('NATIVE_FILTER-identity', 'Legacy', []),
      targets: [
        {
          datasetId: 987,
          datasourceType: DatasourceType.SemanticView,
          column: { name: 'Orders.status' },
          semantic_selection_version: version,
        },
      ],
      time_range: 'Last week',
      time_grains: ['P1D'],
      defaultDataMask: {
        filterState: { value: ['old default'] },
        extraFormData: {
          filters: [
            { col: 'Orders.status', op: 'IN' as const, val: ['old default'] },
          ],
        },
      },
    };
    const state = {
      ...defaultState(),
      dashboardInfo: { metadata: { native_filter_configuration: [filter] } },
      dashboardLayout,
    };
    const onSave = jest
      .fn<
        ReturnType<FiltersConfigModalProps['onSave']>,
        Parameters<FiltersConfigModalProps['onSave']>
      >()
      .mockResolvedValue(undefined);
    const { unmount } = defaultRender(state, {
      ...props,
      onSave,
      createNewOnOpen: false,
    });
    expect(await screen.findByText('Exact match (IN)')).toBeInTheDocument();
    await userEvent.click(
      await screen.findByRole('button', { name: 'Start field selection' }),
    );
    await waitFor(() =>
      expect(
        screen.queryByText('Choose current semantic filter fields'),
      ).not.toBeInTheDocument(),
    );
    expect(getCheckbox(PRE_FILTER_REGEX)).not.toBeChecked();
    expect(getCheckbox(DEFAULT_VALUE_REGEX)).not.toBeChecked();
    expect(screen.queryByText('old default')).not.toBeInTheDocument();
    expect(screen.getByText('Exact match (IN)')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: SAVE_REGEX }));
    expect(await screen.findByText(COLUMN_REQUIRED_REGEX)).toBeInTheDocument();
    expect(onSave).not.toHaveBeenCalled();

    // This ID also spelled the legacy title; only explicit reselection certifies it.
    await userEvent.click(
      screen.getByRole('combobox', { name: 'Column select' }),
    );
    await userEvent.click(await screen.findByText('Orders.status'));
    // Column validation clears the previous save error asynchronously.
    await waitFor(
      () =>
        expect(screen.getByRole('button', { name: SAVE_REGEX })).toBeEnabled(),
      { timeout: 5000 },
    );
    await userEvent.click(screen.getByRole('button', { name: SAVE_REGEX }));
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
    const changes = onSave.mock.calls[0][0].filterChanges;
    expect(changes?.modified).toHaveLength(1);
    const saved = changes?.modified[0];
    const reopened: Filter = JSON.parse(JSON.stringify(saved));
    expect(reopened.targets).toEqual([
      {
        datasetId: 987,
        datasourceType: DatasourceType.SemanticView,
        column: { name: 'Orders.status' },
        semantic_selection_version: 'cube-member-id-v1',
      },
    ]);
    expect(reopened.time_range).toBeUndefined();
    expect(reopened.time_grains).toBeUndefined();
    expect(reopened.defaultDataMask.filterState?.value).toBeUndefined();
    expect(reopened.defaultDataMask.extraFormData?.filters).toBeUndefined();

    unmount();
    const reopenedState = {
      ...state,
      dashboardInfo: { metadata: { native_filter_configuration: [reopened] } },
    };
    defaultRender(reopenedState, { ...props, createNewOnOpen: false });
    expect(await screen.findByText('Orders.status')).toBeInTheDocument();
    expect(
      screen.queryByRole('button', { name: 'Start field selection' }),
    ).not.toBeInTheDocument();
    expect(screen.queryByText('old default')).not.toBeInTheDocument();
  },
);

const partitionedDatasetResult = (evaluable: boolean | null) => {
  const response = datasetResult(id);
  return {
    ...response,
    result: {
      ...response.result,
      columns: [
        ...response.result.columns,
        {
          column_name: 'event_time',
          id: 99,
          type_generic: GenericDataType.Temporal,
          filterable: true,
          is_dttm: true,
        },
      ],
      partition_filter_mapping: {
        active: true,
        evaluable,
        is_monotonic: true,
        mapped_column: 'event_time',
      },
    },
  };
};

const datasetCalls = () =>
  fetchMock.callHistory.calls(`path:/api/v1/dataset/${id}`);

/** Serve the bound dataset with the given verdict; the first route wins. */
const servePartitionedDataset = (evaluable: boolean | null) => {
  fetchMock.removeRoutes();
  fetchMock.clearHistory();
  fetchMock.get(
    `path:/api/v1/dataset/${id}`,
    partitionedDatasetResult(evaluable),
  );
  setupFetchMocks();
};

test('a new filter on a partition-mapped dataset defaults to Last week only on a confirmed verdict', async () => {
  // `evaluable: null` -- never probed, or the verdict expired -- used
  // to get the default, and for a transform that emits no predicate the value
  // list was then narrowed to last week while still scanning every partition.
  servePartitionedDataset(null);
  const { unmount } = defaultRender();
  await waitFor(() => expect(datasetCalls().length).toBeGreaterThan(0));
  await screen.findByText(COLUMN_REGEX);
  expect(getCheckbox(PRE_FILTER_REGEX)).not.toBeChecked();
  unmount();

  // The verdict changes without the dataset changing. A reopened modal reads
  // it afresh rather than replaying the response it saw last time.
  servePartitionedDataset(true);
  defaultRender();
  await waitFor(() => expect(datasetCalls().length).toBeGreaterThan(0));
  await waitFor(() => expect(getCheckbox(PRE_FILTER_REGEX)).toBeChecked());
  expect(await screen.findByText('Last week')).toBeInTheDocument();
}, 30000);

test('rejects a CSS ID given to another filter in the same session', async () => {
  const onSave = jest.fn();
  defaultRender(
    {
      ...defaultState(),
      dashboardInfo: {
        metadata: {
          native_filter_configuration: [
            buildNativeFilter('NATIVE_FILTER-1', 'state', []),
            buildNativeFilter('NATIVE_FILTER-2', 'country', []),
          ],
        },
      },
      dashboardLayout,
    } as ReturnType<typeof defaultState>,
    { ...props, createNewOnOpen: false, onSave },
  );
  const setCssId = async () => {
    fireEvent.change(await screen.findByRole('textbox', { name: 'CSS ID' }), {
      target: { value: 'region' },
    });
  };

  await setCssId();
  await userEvent.click(
    within(screen.getByTestId('filter-title-container')).getAllByRole('tab')[1],
  );
  await setCssId();
  await userEvent.click(screen.getByRole('button', { name: SAVE_REGEX }));

  expect(
    await screen.findByText('This ID is already used on this dashboard.'),
  ).toBeInTheDocument();
  expect(onSave).not.toHaveBeenCalled();
}, 30000);
