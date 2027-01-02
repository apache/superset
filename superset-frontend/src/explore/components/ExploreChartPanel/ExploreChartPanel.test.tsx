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
import React, { isValidElement, useCallback, useState } from 'react';
import fetchMock from 'fetch-mock';
import {
  render,
  screen,
  userEvent,
  waitFor,
  within,
} from 'spec/helpers/testing-library';
import {
  getChartMetadataRegistry,
  ChartMetadata,
  VizType,
} from '@superset-ui/core';
import { logging } from '@apache-superset/core/utils';
import ChartContainerComponent from 'src/explore/components/ExploreChartPanel';
import {
  ExploreStandaloneMode,
  LEGACY_AGGREGATION_TAG,
} from 'src/explore/constants';
import { setItem, LocalStorageKeys } from 'src/utils/localStorageHelpers';

jest.mock('./StandaloneDownloadControl', () => ({
  __esModule: true,
  default: () => (
    <button type="button" data-test="standalone-download-button">
      Download
    </button>
  ),
}));

// Cast to accept partial mock props in tests
const ChartContainer = ChartContainerComponent as unknown as React.FC<
  Record<string, any>
>;

const createProps = (overrides = {}) => ({
  sliceName: 'Trend Line',
  height: '500px',
  actions: {},
  can_overwrite: false,
  can_download: false,
  containerId: 'foo',
  width: '500px',
  isStarred: false,
  vizType: VizType.Histogram,
  chart: {
    id: 1,
    latestQueryFormData: {
      viz_type: VizType.Histogram,
      datasource: '49__table',
      slice_id: 318,
      url_params: {},
      granularity_sqla: 'time_start',
      time_range: 'No filter',
      all_columns_x: ['age'],
      adhoc_filters: [],
      row_limit: 10000,
      groupby: null,
      color_scheme: 'supersetColors',
      label_colors: {},
      link_length: '25',
      x_axis_label: 'age',
      y_axis_label: 'count',
    },
    chartStatus: 'rendered',
    queriesResponse: [{ is_cached: true }],
  },
  ...overrides,
});

jest.setTimeout(10000);

afterEach(() => {
  fetchMock.removeRoutes();
  fetchMock.clearHistory();
  window.history.replaceState({}, '', window.location.pathname);
});

test('renders when vizType is line', () => {
  const props = createProps();
  expect(isValidElement(<ChartContainer {...props} />)).toBe(true);
});

test('renders with alert banner', async () => {
  const props = createProps({
    chartIsStale: true,
    chart: { chartStatus: 'rendered', queriesResponse: [{}] },
  });
  getChartMetadataRegistry().registerValue(
    VizType.Histogram,
    new ChartMetadata({
      name: 'fake table',
      thumbnail: '.png',
    }),
  );
  render(<ChartContainer {...props} />, { useRedux: true });
  expect(await screen.findByText('Your chart is not up to date')).toBeVisible();
});

test('doesnt render alert banner when no changes in control panel were made (chart is not stale)', async () => {
  const props = createProps({
    chartIsStale: false,
  });
  render(<ChartContainer {...props} />, { useRedux: true });
  expect(await screen.findByText(/cached/i)).toBeInTheDocument();
  expect(
    screen.queryByText('Your chart is not up to date'),
  ).not.toBeInTheDocument();
});

test('doesnt render alert banner when chart not created yet (no queries response)', async () => {
  const props = createProps({
    chartIsStale: true,
    chart: { queriesResponse: [] },
  });
  render(<ChartContainer {...props} />, { useRedux: true });
  expect(await screen.findByRole('timer')).toBeInTheDocument();
  expect(
    screen.queryByText('Your chart is not up to date'),
  ).not.toBeInTheDocument();
});

test('renders prompt to fill required controls when required control removed', async () => {
  const props = createProps({
    chartIsStale: true,
    chart: { chartStatus: 'rendered', queriesResponse: [{}] },
    errorMessage: 'error',
  });
  render(<ChartContainer {...props} />, { useRedux: true });
  expect(
    await screen.findByText('Required control values have been removed'),
  ).toBeVisible();
});

test('should render cached button and call expected actions', async () => {
  const setForceQuery = jest.fn();
  const postChartFormData = jest.fn();
  const updateQueryFormData = jest.fn();
  const props = createProps({
    actions: {
      setForceQuery,
      postChartFormData,
      updateQueryFormData,
    },
  });
  render(<ChartContainer {...props} />, { useRedux: true });

  const cached = await screen.findByText('Cached');
  expect(cached).toBeInTheDocument();

  await userEvent.click(cached);
  expect(setForceQuery).toHaveBeenCalledTimes(1);
  expect(postChartFormData).toHaveBeenCalledTimes(1);
  expect(updateQueryFormData).toHaveBeenCalledTimes(1);
});

test('should hide cached button', async () => {
  const props = createProps({
    chart: {
      chartStatus: 'rendered',
      queriesResponse: [{ is_cached: false }],
    },
  });
  render(<ChartContainer {...props} />, { useRedux: true });
  expect(await screen.findByRole('timer')).toBeInTheDocument();
  expect(screen.queryByText(/cached/i)).not.toBeInTheDocument();
});

test('hides gutter when collapsing data panel', async () => {
  const props = createProps();
  setItem(LocalStorageKeys.IsDatapanelOpen, true);
  const { container } = render(<ChartContainer {...props} />, {
    useRedux: true,
  });
  const tabpanel = screen.getByRole('tabpanel', { name: /results/i });
  expect(
    await within(tabpanel).findByText(/0 rows/i, undefined, {
      timeout: 5000,
    }),
  ).toBeInTheDocument();

  const gutter = container.querySelector('.gutter');
  expect(gutter).toBeVisible();

  await userEvent.click(screen.getByLabelText('Collapse data panel'));
  expect(await screen.findByRole('timer')).toBeInTheDocument();
  expect(gutter).not.toBeVisible();
});

test('does not render standalone download control when show_download is absent', () => {
  const props = createProps({
    standalone: ExploreStandaloneMode.HideNav,
    can_download: true,
  });

  render(<ChartContainer {...props} />, { useRedux: true });

  expect(
    screen.queryByTestId('standalone-download-button'),
  ).not.toBeInTheDocument();
});

test('does not render standalone download control when show_download is disabled', () => {
  window.history.replaceState({}, '', '?show_download=0');

  const props = createProps({
    standalone: ExploreStandaloneMode.HideNav,
    can_download: true,
  });

  render(<ChartContainer {...props} />, { useRedux: true });

  expect(
    screen.queryByTestId('standalone-download-button'),
  ).not.toBeInTheDocument();
});

test('renders standalone download control when show_download is enabled and user can download', () => {
  window.history.replaceState({}, '', '?show_download=1');

  const props = createProps({
    standalone: ExploreStandaloneMode.HideNav,
    can_download: true,
  });

  render(<ChartContainer {...props} />, { useRedux: true });

  expect(screen.getByTestId('standalone-download-button')).toBeInTheDocument();
});

test('does not render standalone download control when user cannot download', () => {
  window.history.replaceState({}, '', '?show_download=1');

  const props = createProps({
    standalone: ExploreStandaloneMode.HideNav,
    can_download: false,
  });

  render(<ChartContainer {...props} />, { useRedux: true });

  expect(
    screen.queryByTestId('standalone-download-button'),
  ).not.toBeInTheDocument();
});

test('does not render standalone download control outside standalone mode', () => {
  window.history.replaceState({}, '', '?show_download=1');

  const props = createProps({
    standalone: ExploreStandaloneMode.None,
    can_download: true,
  });

  render(<ChartContainer {...props} />, { useRedux: true });

  expect(
    screen.queryByTestId('standalone-download-button'),
  ).not.toBeInTheDocument();
});

test('shows the legacy aggregation notice for a tagged saved pivot table', async () => {
  fetchMock.get('glob:*/api/v1/chart/318', {
    result: {
      tags: [{ id: 7, name: LEGACY_AGGREGATION_TAG, type: 1 }],
    },
  });
  const props = createProps({
    vizType: 'pivot_table_v2',
    slice: { slice_id: 318, form_data: {}, query_context: {} },
  });

  render(<ChartContainer {...props} />, { useRedux: true });

  expect(
    await screen.findByText(
      'This chart was updated to use the restored aggregation',
    ),
  ).toBeInTheDocument();
});

test('dashboard-bound session queries with dashboardId in the form data', async () => {
  const setForceQuery = jest.fn();
  const postChartFormData = jest.fn();
  const updateQueryFormData = jest.fn();
  const props = createProps({
    actions: {
      setForceQuery,
      postChartFormData,
      updateQueryFormData,
    },
    dashboardId: 7,
    form_data: {
      viz_type: VizType.Histogram,
      datasource: '49__table',
      slice_id: 318,
    },
  });
  render(<ChartContainer {...props} />, { useRedux: true });

  const cached = await screen.findByText('Cached');
  await userEvent.click(cached);

  expect(postChartFormData).toHaveBeenCalledTimes(1);
  expect(postChartFormData.mock.calls[0][0]).toEqual(
    expect.objectContaining({ slice_id: 318, dashboardId: 7 }),
  );
});

test('the time range reason Retry shows loading while it retries', async () => {
  const props = createProps({
    timeRangeReason: 'Range is longer than 90 days.',
  });
  const RetryingPanel = () => {
    const [retrying, setRetrying] = useState(false);
    const onRetry = useCallback(() => setRetrying(true), []);
    return (
      <ChartContainer
        {...props}
        onTimeRangeReasonRetry={onRetry}
        timeRangeRetrying={retrying}
      />
    );
  };
  render(<RetryingPanel />, { useRedux: true });
  const retry = screen.getByRole('button', { name: 'Retry' });
  expect(retry).not.toHaveClass('ant-btn-loading');

  await userEvent.click(retry);

  expect(screen.getByRole('button', { name: /Retry/ })).toHaveClass(
    'ant-btn-loading',
  );
});

const buildFormData = () => ({
  ...createProps().chart.latestQueryFormData,
});

test('sends the chart changed_on its background query context was built from', async () => {
  fetchMock.put('glob:*/api/v1/chart/318', { id: 318 });
  const props = createProps({
    slice: {
      slice_id: 318,
      slice_name: 'Trend Line',
      changed_on: '2026-12-22T10:00:00.123456',
      query_context: null,
      form_data: buildFormData(),
    },
  });
  render(<ChartContainer {...props} />, { useRedux: true });

  await waitFor(() =>
    expect(fetchMock.callHistory.calls('glob:*/api/v1/chart/318')).toHaveLength(
      1,
    ),
  );
  const [call] = fetchMock.callHistory.calls('glob:*/api/v1/chart/318');
  const body = JSON.parse(call.options.body as string);
  expect(body.query_context_generation).toBe(true);
  expect(body.query_context_basis_changed_on).toBe(
    '2026-12-22T10:00:00.123456',
  );
});

test.each([
  {
    refusal: 'a chart that changed since it was loaded',
    response: {
      message: 'Chart changed; reload before retrying.',
      reason: 'query_context_basis_changed',
    },
    level: 'debug' as const,
  },
  {
    refusal: 'an invalid query context',
    response: {
      message: {
        query_context: [
          'The query context datasource does not match the chart datasource',
        ],
      },
    },
    level: 'warn' as const,
  },
])(
  'a background query context save refused for $refusal is logged at $level',
  async ({ response, level }) => {
    const debugSpy = jest.spyOn(logging, 'debug').mockImplementation();
    const warnSpy = jest.spyOn(logging, 'warn').mockImplementation();
    const skipped = (spy: jest.SpyInstance) =>
      spy.mock.calls.filter(
        ([message]) => message === 'Skipped background query context backfill',
      );
    fetchMock.put('glob:*/api/v1/chart/319', { status: 422, body: response });
    render(
      <ChartContainer
        {...createProps({
          slice: {
            slice_id: 319,
            changed_on: '2026-12-22T10:00:00.123456',
            query_context: null,
            form_data: buildFormData(),
          },
        })}
      />,
      { useRedux: true },
    );

    try {
      const [expected, other] =
        level === 'debug' ? [debugSpy, warnSpy] : [warnSpy, debugSpy];
      await waitFor(() => expect(skipped(expected)).toHaveLength(1));
      expect(skipped(other)).toHaveLength(0);
    } finally {
      debugSpy.mockRestore();
      warnSpy.mockRestore();
      fetchMock.removeRoute('glob:*/api/v1/chart/319');
    }
  },
);
