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
import { isEqual } from 'lodash-es';
import { Preset, type Level, type Policy } from '@superset-ui/core';
import chartQueries from 'spec/fixtures/mockChartQueries';
import {
  dashboardLayout,
  dashboardLayoutWithTabs,
} from 'spec/fixtures/mockDashboardLayout';
import mockDatasource from 'spec/fixtures/mockDatasource';
import { buildNativeFilter } from 'spec/fixtures/mockNativeFilters';
import reducerIndex from 'spec/helpers/reducerIndex';
import {
  checkBound,
  checkLimit,
  lookBackFailure,
  lookForwardFailure,
  mockTimeRangeCheck,
  spanFailure,
  unboundedFailure,
  type CheckAnswer,
  type CheckRequest,
} from 'spec/helpers/timeRangeCheck';
import type { RootState } from 'src/dashboard/types';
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
import {
  RangeFilterPlugin,
  SelectFilterPlugin,
  TimeFilterPlugin,
} from 'src/filters/components';
import { DateFilterTestKey } from 'src/explore/components/controls/DateFilterControl/utils';
import FiltersConfigModal from '../FiltersConfigModal';

export class MainPreset extends Preset {
  constructor() {
    super({
      name: 'Filters',
      plugins: [
        new SelectFilterPlugin().configure({ key: 'filter_select' }),
        new RangeFilterPlugin().configure({ key: 'filter_range' }),
        new TimeFilterPlugin().configure({ key: 'filter_time' }),
      ],
    });
  }
}

export const LIMITS = 'glob:*/api/v1/dashboard/1/time_range_limits/';
export const CHART_DATA = 'glob:*/api/v1/chart/data*';
export const LIMITS_FAILED =
  'Time range limits could not be loaded. Queries are paused to protect the database.';
export const LAST_YEAR_FAILURE = 'Longer than this dashboard allows (3 months)';
export const LIMITS_ALERT = 'This dashboard limits time ranges to 3 months.';
export const LIMITS_SHOWN = /Limit on this|This dashboard limits/;
export const REQUIRED_TITLE =
  /^filter has default value \(required while time range limits are on\)/i;
export const DEFAULT_VALUE = /^filter has default value$/i;
export const PLAIN_OR_REQUIRED = /^filter has default value/i;
export const ALERT_TITLE = 'Values load after you save';
export const LIMIT_ERROR = {
  message: 'Choose a start and an end date. Time range limits are on.',
  error_type: 'TIME_RANGE_LIMIT_ERROR',
  level: 'error',
  extra: { reason_code: 'UNBOUNDED_RANGE' },
};

export const rule = (quantity: number, timeGrain: string) => ({
  quantity,
  time_grain: timeGrain,
});

export const policy = (rules: Partial<Policy> = {}): Policy => ({
  max_span: null,
  max_look_back: null,
  max_look_forward: null,
  ...rules,
});

export const POLICY_A = policy({
  max_span: rule(3, 'P1M'),
  max_look_back: rule(13, 'P1M'),
  max_look_forward: rule(0, 'P1D'),
});

export const payload = (
  dashboard: Policy | null = POLICY_A,
  extra: Record<string, unknown> = {},
) => ({
  result: {
    schema_version: 1,
    global_revision: 0,
    global: policy(),
    dashboard: dashboard ?? policy(),
    datasets: [],
    timezone: 'Europe/Warsaw',
    ...extra,
  },
});

let delays: Record<string, number> = {};
let delayedPending = 0;

export const delayedAnswersPending = () => delayedPending;

export const setDelays = (next: Record<string, number>) => {
  delays = next;
};
let limitsAnswer: unknown;

export const setLimitsAnswer = (answer: unknown) => {
  limitsAnswer = answer;
};

/*
 * The server's answers at 2025-05-31 14:30 UTC, per policy. The limit line
 * says "this dashboard" in filter settings and differs for the checks of
 * unopened filters and pre-filters, which are sent without `on_dashboard`.
 */
const NO_POLICY = policy();

const A_SPAN = checkLimit('dashboard', 3, 'P1M', '3 months');
const A_LOOK_BACK = checkLimit('dashboard', 13, 'P1M', '13 months');
const A_LOOK_FORWARD = checkLimit('dashboard', 0, 'P1D', '0 days');
const FOUR_WEEKS = checkLimit('dataset', 4, 'P1W', '4 weeks');
const NINETY_DAYS = checkLimit('dataset', 90, 'P1D', '90 days');

const EARLIEST_START_13_MONTHS = checkBound(
  '2024-04-30T00:00:00',
  'Apr 30, 2024 (13 months ago)',
  'Before the earliest start allowed (Apr 30, 2024)',
);
const LATEST_END_TODAY = checkBound(
  '2025-06-01T00:00:00',
  'today',
  'After today',
  { zero: true },
);

type PolicyAnswer = {
  levels: Level[];
  dashboardLine: string;
  line: string;
  answer: CheckAnswer;
};

const POLICY_ANSWERS: PolicyAnswer[] = [
  {
    levels: [
      { source: 'global', policy: NO_POLICY },
      { source: 'dashboard', policy: POLICY_A },
    ],
    dashboardLine:
      'Limit on this dashboard: up to 3 months, within the last 13 months, no future dates',
    line: 'Limit on this dashboard: up to 3 months, within the last 13 months, no future dates.',
    answer: {
      limits: {
        earliest_start: EARLIEST_START_13_MONTHS,
        latest_end: LATEST_END_TODAY,
        today_span: A_SPAN,
        use_last: {
          value: 'DATEADD(DATETIME("today"), -3, month) : today',
          label: '3 months',
        },
        line_parts:
          'up to 3 months, within the last 13 months, no future dates',
      },
      ranges: {
        '2025-01-01 : ': {
          since: '2025-01-01T00:00:00',
          until: null,
          failures: [unboundedFailure('An end date is required.', 'end')],
        },
        'Current day': {
          since: '2025-05-31T00:00:00',
          until: '2025-06-01T00:00:00',
        },
        'Current month': {
          since: '2025-05-01T00:00:00',
          until: '2025-06-01T00:00:00',
        },
        'Current quarter': {
          since: '2025-04-01T00:00:00',
          until: '2025-07-01T00:00:00',
          failures: [
            lookForwardFailure(A_LOOK_FORWARD, 'today', '2025-06-01T00:00:00'),
          ],
        },
        'Current week': {
          since: '2025-05-26T00:00:00',
          until: '2025-06-02T00:00:00',
          failures: [
            lookForwardFailure(A_LOOK_FORWARD, 'today', '2025-06-01T00:00:00'),
          ],
        },
        'Current year': {
          since: '2025-01-01T00:00:00',
          until: '2026-01-01T00:00:00',
          failures: [
            spanFailure(A_SPAN, '12 months', '2025-10-01T00:00:00'),
            lookForwardFailure(A_LOOK_FORWARD, 'today', '2025-06-01T00:00:00'),
          ],
        },
        'Last day': {
          since: '2025-05-30T00:00:00',
          until: '2025-05-31T00:00:00',
        },
        'Last month': {
          since: '2025-04-30T00:00:00',
          until: '2025-05-31T00:00:00',
        },
        'Last quarter': {
          since: '2025-02-28T00:00:00',
          until: '2025-05-31T00:00:00',
        },
        'Last week': {
          since: '2025-05-24T00:00:00',
          until: '2025-05-31T00:00:00',
        },
        'Last year': {
          since: '2024-05-31T00:00:00',
          until: '2025-05-31T00:00:00',
          failures: [spanFailure(A_SPAN, '12 months', '2025-02-28T00:00:00')],
        },
        'No filter': {
          since: null,
          until: null,
          failures: [
            unboundedFailure(
              'Choose a start and an end date. Time range limits are on.',
            ),
          ],
        },
        'month to date': {
          since: '2025-05-01T00:00:00',
          until: '2025-06-01T00:00:00',
        },
        'previous calendar month': {
          since: '2025-04-01T00:00:00',
          until: '2025-05-01T00:00:00',
        },
        'previous calendar quarter': {
          since: '2025-01-01T00:00:00',
          until: '2025-04-01T00:00:00',
        },
        'previous calendar week': {
          since: '2025-05-19T00:00:00',
          until: '2025-05-26T00:00:00',
        },
        'previous calendar year': {
          since: '2024-01-01T00:00:00',
          until: '2025-01-01T00:00:00',
          failures: [
            spanFailure(A_SPAN, '12 months', '2024-10-01T00:00:00'),
            lookBackFailure(
              A_LOOK_BACK,
              'Apr 30, 2024 (13 months ago)',
              '2024-04-30T00:00:00',
            ),
          ],
        },
        'quarter to date': {
          since: '2025-04-01T00:00:00',
          until: '2025-06-01T00:00:00',
        },
        'week to date': {
          since: '2025-05-26T00:00:00',
          until: '2025-06-01T00:00:00',
        },
        'year to date': {
          since: '2025-01-01T00:00:00',
          until: '2025-06-01T00:00:00',
          failures: [spanFailure(A_SPAN, '5 months', '2025-03-01T00:00:00')],
        },
      },
    },
  },
  {
    levels: [
      { source: 'global', policy: NO_POLICY },
      {
        source: 'dashboard',
        policy: policy({
          max_look_back: rule(13, 'P1M'),
          max_look_forward: rule(0, 'P1D'),
        }),
      },
    ],
    dashboardLine:
      'Limit on this dashboard: within the last 13 months, no future dates',
    line: 'Limit on this dashboard: within the last 13 months, no future dates.',
    answer: {
      limits: {
        earliest_start: EARLIEST_START_13_MONTHS,
        latest_end: LATEST_END_TODAY,
        line_parts: 'within the last 13 months, no future dates',
      },
      ranges: {
        'Last quarter': {
          since: '2025-02-28T00:00:00',
          until: '2025-05-31T00:00:00',
        },
      },
    },
  },
  {
    levels: [
      { source: 'global', policy: NO_POLICY },
      { source: 'dataset', policy: policy({ max_span: rule(4, 'P1W') }) },
      { source: 'dashboard', policy: NO_POLICY },
    ],
    dashboardLine: 'Limit on this dashboard: up to 4 weeks',
    line: 'Limit on this dataset: up to 4 weeks.',
    answer: {
      limits: {
        today_span: FOUR_WEEKS,
        use_last: {
          value: 'DATEADD(DATETIME("today"), -4, week) : today',
          label: '4 weeks',
        },
        line_parts: 'up to 4 weeks',
      },
      ranges: {
        'Last quarter': {
          since: '2025-02-28T00:00:00',
          until: '2025-05-31T00:00:00',
          failures: [
            spanFailure(FOUR_WEEKS, '14 weeks', '2025-05-03T00:00:00'),
          ],
        },
      },
    },
  },
  {
    levels: [
      { source: 'global', policy: NO_POLICY },
      { source: 'dataset', policy: policy({ max_span: rule(90, 'P1D') }) },
      { source: 'dashboard', policy: NO_POLICY },
    ],
    dashboardLine: 'Limit on this dashboard: up to 90 days',
    line: 'Limit on this dataset: up to 90 days.',
    answer: {
      limits: {
        today_span: NINETY_DAYS,
        use_last: {
          value: 'DATEADD(DATETIME("today"), -90, day) : today',
          label: '90 days',
        },
        line_parts: 'up to 90 days',
      },
      ranges: {
        'Current day': {
          since: '2025-05-31T00:00:00',
          until: '2025-06-01T00:00:00',
        },
        'Current month': {
          since: '2025-05-01T00:00:00',
          until: '2025-06-01T00:00:00',
        },
        'Current quarter': {
          since: '2025-04-01T00:00:00',
          until: '2025-07-01T00:00:00',
          failures: [
            spanFailure(NINETY_DAYS, '91 days', '2025-04-02T00:00:00'),
          ],
        },
        'Current week': {
          since: '2025-05-26T00:00:00',
          until: '2025-06-02T00:00:00',
        },
        'Current year': {
          since: '2025-01-01T00:00:00',
          until: '2026-01-01T00:00:00',
          failures: [
            spanFailure(NINETY_DAYS, '365 days', '2025-10-03T00:00:00'),
          ],
        },
        'Last day': {
          since: '2025-05-30T00:00:00',
          until: '2025-05-31T00:00:00',
        },
        'Last month': {
          since: '2025-04-30T00:00:00',
          until: '2025-05-31T00:00:00',
        },
        'Last quarter': {
          since: '2025-02-28T00:00:00',
          until: '2025-05-31T00:00:00',
          failures: [
            spanFailure(NINETY_DAYS, '92 days', '2025-03-02T00:00:00'),
          ],
        },
        'Last week': {
          since: '2025-05-24T00:00:00',
          until: '2025-05-31T00:00:00',
        },
        'Last year': {
          since: '2024-05-31T00:00:00',
          until: '2025-05-31T00:00:00',
          failures: [
            spanFailure(NINETY_DAYS, '365 days', '2025-03-02T00:00:00'),
          ],
        },
        'month to date': {
          since: '2025-05-01T00:00:00',
          until: '2025-06-01T00:00:00',
        },
        'previous calendar month': {
          since: '2025-04-01T00:00:00',
          until: '2025-05-01T00:00:00',
        },
        'previous calendar quarter': {
          since: '2025-01-01T00:00:00',
          until: '2025-04-01T00:00:00',
        },
        'previous calendar week': {
          since: '2025-05-19T00:00:00',
          until: '2025-05-26T00:00:00',
        },
        'previous calendar year': {
          since: '2024-01-01T00:00:00',
          until: '2025-01-01T00:00:00',
          failures: [
            spanFailure(NINETY_DAYS, '366 days', '2024-10-03T00:00:00'),
          ],
        },
        'quarter to date': {
          since: '2025-04-01T00:00:00',
          until: '2025-06-01T00:00:00',
        },
        'week to date': {
          since: '2025-05-26T00:00:00',
          until: '2025-06-01T00:00:00',
        },
        'year to date': {
          since: '2025-01-01T00:00:00',
          until: '2025-06-01T00:00:00',
          failures: [
            spanFailure(NINETY_DAYS, '151 days', '2025-03-03T00:00:00'),
          ],
        },
      },
    },
  },
];

const answerFor = (request: CheckRequest): CheckAnswer => {
  const known = POLICY_ANSWERS.find(entry =>
    isEqual(entry.levels, request.levels),
  );
  if (!known) {
    return { ranges: {} };
  }
  return {
    ...known.answer,
    limits: {
      ...known.answer.limits,
      line: request.on_dashboard ? known.dashboardLine : known.line,
    },
  };
};

export function mockTimeRange() {
  mockTimeRangeCheck(async request => {
    const delay = Math.max(
      0,
      ...request.ranges.map(range => delays[range.time_range] ?? 0),
    );
    if (delay) {
      delayedPending += 1;
      await new Promise(done => setTimeout(done, delay));
      delayedPending -= 1;
    }
    return answerFor(request);
  });
}

export const datasetResult = {
  id: 1,
  result: {
    metrics: [],
    columns: [{ column_name: 'state', filterable: true }],
    table_name: 'birth_names',
    database: { id: 1, database_name: 'examples' },
    datasource_type: 'table',
    schema: 'public',
    id: 1,
  },
};

export function mockServer({
  limits = payload() as unknown,
  chartData = {
    result: [
      { status: 'success', data: [{ state: 'CA' }], applied_filters: [] },
    ],
  } as unknown,
  secondDataset = false,
} = {}) {
  limitsAnswer = limits;
  fetchMock.get(LIMITS, () => limitsAnswer as object);
  mockTimeRange();
  fetchMock.get('glob:*/api/v1/dataset/1*', datasetResult);
  if (secondDataset) {
    // A new filter starts on the fixtures' most used dataset, 7.
    fetchMock.get('glob:*/api/v1/dataset/7*', {
      id: 7,
      result: { ...datasetResult.result, id: 7 },
    });
    fetchMock.get('glob:*/api/v1/dataset/2*', {
      id: 2,
      result: { ...datasetResult.result, id: 2, table_name: 'second_table' },
    });
  }
  fetchMock.get(
    'glob:*/api/v1/dataset/?*',
    secondDataset
      ? {
          result: [
            {
              id: 2,
              table_name: 'second_table',
              database: { database_name: 'examples' },
              schema: 'public',
            },
          ],
          count: 1,
        }
      : { result: [], count: 0 },
  );
  fetchMock.post(CHART_DATA, chartData as object);
}

export const timeFilter = (id: string, value?: string, name = 'Date') => ({
  id,
  name,
  filterType: 'filter_time',
  targets: [{}],
  controlValues: {},
  defaultDataMask: {
    extraFormData: value ? { time_range: value } : {},
    filterState: { value },
    ownState: {},
  },
  cascadeParentIds: [],
  scope: { rootPath: ['ROOT_ID'], excluded: [] },
  type: 'NATIVE_FILTER',
  description: '',
});

export const selectFilter = (id = 'NATIVE_FILTER-S1') => {
  const filter = buildNativeFilter(id, 'state', []);
  return { ...filter, defaultDataMask: { extraFormData: {}, filterState: {} } };
};

export type Config = Record<string, unknown>[];

export function renderModal(
  config: Config,
  {
    initialFilterId,
    createNewOnOpen = false,
    // A pending save keeps the modal open, as the tests only read its changes.
    onSave = jest.fn(() => new Promise<void>(() => {})),
    customizations = [],
    timeRangeLimits,
    canEdit = false,
    onCancel = jest.fn(),
    sliceIds,
    layout = dashboardLayout,
  }: {
    initialFilterId?: string;
    createNewOnOpen?: boolean;
    onSave?: jest.Mock;
    customizations?: Config;
    timeRangeLimits?: Record<string, unknown>;
    canEdit?: boolean;
    onCancel?: jest.Mock;
    sliceIds?: number[];
    layout?: typeof dashboardLayout | typeof dashboardLayoutWithTabs;
  } = {},
) {
  const store = createStore(
    {
      datasources: { ...mockDatasource },
      charts: chartQueries,
      dashboardLayout: layout,
      ...(sliceIds ? { dashboardState: { sliceIds } } : {}),
      dashboardInfo: {
        id: 1,
        metadata: {
          native_filter_configuration: config,
          chart_customization_config: customizations,
        },
        ...(canEdit ? { dash_edit_perm: true, userId: '1' } : {}),
      },
      ...(timeRangeLimits ? { timeRangeLimits } : {}),
    },
    reducerIndex,
  );
  render(
    <FiltersConfigModal
      isOpen
      createNewOnOpen={createNewOnOpen}
      initialFilterId={initialFilterId}
      onSave={onSave}
      onCancel={onCancel}
    />,
    { store, useDnd: true },
  );
  const requestedSection = () =>
    (store.getState() as unknown as RootState).dashboardState
      .propertiesModalSection;
  return Object.assign(onSave, { requestedSection });
}

export const limitCalls = () => fetchMock.callHistory.calls(LIMITS).length;

export const previewCalls = () =>
  fetchMock.callHistory
    .calls(CHART_DATA)
    .map(call => JSON.parse(call.options.body as string).form_data);

// Role queries are slow on the whole modal, so the busiest lookups use ids.
export const saveButton = () =>
  screen.getByTestId('native-filter-modal-save-button');

export const nameInputs = () =>
  screen.getAllByTestId('filters-config-modal__name-input');

export const visibleNameInput = () =>
  nameInputs().find(
    input => !input.closest('[style*="display: none"]'),
  ) as HTMLElement;

export const defaultValueBox = () =>
  Array.from(document.querySelectorAll('.ant-checkbox-wrapper'))
    .find(
      label =>
        PLAIN_OR_REQUIRED.test(label.textContent ?? '') &&
        !label.closest('[style*="display: none"]'),
    )
    ?.querySelector('input') as HTMLInputElement;

export const listTab = (name: string) =>
  Array.from(document.querySelectorAll<HTMLElement>('[role="tab"]')).find(tab =>
    tab.textContent?.startsWith(name),
  ) as HTMLElement;

export const typeName = (name: string) =>
  fireEvent.change(visibleNameInput(), { target: { value: name } });

export async function rename(name = 'Renamed') {
  typeName(name);
  await waitFor(() => expect(saveButton()).toBeEnabled(), { timeout: 3000 });
}

const openDropdown = () => {
  const dropdowns = Array.from(
    document.querySelectorAll<HTMLElement>(
      '.ant-select-dropdown:not(.ant-select-dropdown-hidden)',
    ),
  );
  return dropdowns[dropdowns.length - 1];
};

export const pickOpenOption = async (text: RegExp) => {
  const option = await waitFor(() => within(openDropdown()).getByText(text));
  await userEvent.click(option);
};

export const flush = () => act(() => new Promise(done => setTimeout(done, 0)));

export const rejectPreview = (error = LIMIT_ERROR) => ({
  status: 400,
  body: { errors: [error] },
  headers: { 'Content-Type': 'application/json' },
});

export const typedCalls = () =>
  previewCalls().filter(formData => formData.type === 'NATIVE_FILTER');

export const previewAlert = () => screen.queryByText(ALERT_TITLE);

export const slot = () =>
  document.querySelector('[data-test="default-input"]') as HTMLElement | null;

export const defaultSlot = () =>
  document.querySelector('[data-test="default-input"]') as HTMLElement;

export const pickerTrigger = (container: HTMLElement) =>
  within(
    within(container).getByTestId(DateFilterTestKey.PopoverOverlay),
  ).getByRole('button');

export const slotTrigger = () => pickerTrigger(defaultSlot());

export const explain = () =>
  defaultSlot().querySelector('.ant-form-item-explain') as HTMLElement | null;

export const explainAlert = () =>
  defaultSlot().querySelector('.ant-form-item-explain [role="alert"]');
