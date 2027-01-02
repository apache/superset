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

// Mock isMatrixifyEnabled before loading any modules
import fetchMock from 'fetch-mock';
import type { ReactNode } from 'react';
import {
  getChartControlPanelRegistry,
  getChartMetadataRegistry,
  ChartMetadata,
  FeatureFlag,
  VizType,
  QueryFormData,
} from '@superset-ui/core';
import { getStandardizedControls } from '@superset-ui/chart-controls';
import { QUERY_MODE_REQUISITES } from 'src/explore/constants';
import { URL_PARAMS } from 'src/constants';
import { getUrlParam } from 'src/utils/urlUtils';
import { MemoryRouter, Route, Router } from 'react-router-dom';
import type { RouteComponentProps } from 'react-router-dom';
import { createMemoryHistory } from 'history';
import {
  act,
  render,
  screen,
  userEvent,
  waitFor,
  createStore,
} from 'spec/helpers/testing-library';
import { Store } from '@reduxjs/toolkit';
import reducerIndex from 'spec/helpers/reducerIndex';
import * as exploreActions from 'src/explore/actions/exploreActions';
import * as chartActions from 'src/components/Chart/chartAction';
import * as datasourceActions from 'src/dashboard/actions/datasources';
import { timeRangeLimitsActions } from 'src/explore/actions/timeRangeLimitsActions';
import type { ExplorePageState } from 'src/explore/types';
import { selectCompatibleDimensionNames } from 'src/explore/selectors/compatibility';
import type { VersionHistoryState } from 'src/features/versionHistory/types';
import ExploreViewContainer from '.';

jest.doMock('@superset-ui/core', () => ({
  __esModule: true,
  ...jest.requireActual('@superset-ui/core'),
  isMatrixifyEnabled: jest.fn(() => false),
}));

const reduxState = {
  explore: {
    controls: {
      datasource: { value: '1__table' },
      viz_type: { value: VizType.Table },
    },
    datasource: {
      id: 1,
      type: 'table',
      columns: [{ is_dttm: false }],
      metrics: [{ id: 1, metric_name: 'count' }],
    },
    isStarred: false,
    slice: {
      slice_id: 1,
    },
    metadata: {
      created_on_humanized: 'a week ago',
      changed_on_humanized: '2 days ago',
      created_by: 'John Doe',
      changed_by: 'John Doe',
      dashboards: [{ id: 1, dashboard_title: 'Test' }],
    },
  },
  charts: {
    1: {
      id: 1,
      latestQueryFormData: {
        datasource: '1__table',
        viz_type: VizType.Table,
      },
    },
  },
  user: {
    userId: 1,
  },
  common: { conf: { SUPERSET_WEBSERVER_TIMEOUT: 60 } },
  datasources: {
    '1__table': {
      id: 1,
      type: 'table',
      columns: [{ is_dttm: false }],
      metrics: [{ id: 1, metric_name: 'count' }],
    },
  },
};

const KEY = 'aWrs7w29sd';
const SEARCH = `?form_data_key=${KEY}&dataset_id=1`;

jest.mock(
  'src/explore/components/ExploreChartPanel/useResizeDetectorByObserver',
  () => ({
    __esModule: true,
    default: () => ({ height: 100, width: 100 }),
  }),
);

jest.mock('re-resizable', () => ({
  Resizable: ({ children }: { children: ReactNode }) => <div>{children}</div>,
}));

jest.mock('../ExploreChartPanel', () => ({
  __esModule: true,
  default: function MockExploreChartPanel({
    standalone,
    onQuery,
  }: {
    standalone?: number;
    onQuery?: () => void;
  }) {
    const { useEffect, useRef } = jest.requireActual('react');
    const { ExploreStandaloneMode } = jest.requireActual(
      'src/explore/constants',
    );
    const hasQueried = useRef(false);

    useEffect(() => {
      if (!hasQueried.current) {
        hasQueried.current = true;
        onQuery?.();
      }
    }, [onQuery]);

    // Distinct markers per mode so a test can tell mode 2 from mode 0: both
    // render the editor, and asserting only the absence of `standalone-app`
    // would pass for either.
    const marker =
      standalone === ExploreStandaloneMode.HideNav
        ? 'standalone-app'
        : standalone === ExploreStandaloneMode.HideNavShowControls
          ? 'explore-chart-panel-hide-nav'
          : 'explore-chart-panel';

    return <div data-test={marker} />;
  },
}));

jest.mock('../ControlPanelsContainer', () => ({
  __esModule: true,
  default: ({
    onQuery,
    buttonErrorMessage,
    errorMessage,
    chartIsStale,
  }: {
    onQuery: () => void;
    buttonErrorMessage?: ReactNode;
    errorMessage?: ReactNode;
    chartIsStale?: boolean;
  }) => {
    const { RunQueryButton } = jest.requireActual('../RunQueryButton');
    const message = buttonErrorMessage ?? errorMessage;

    return (
      <div
        data-test="control-panels-container"
        data-stale={String(!!chartIsStale)}
        data-has-button-error={String(!!buttonErrorMessage)}
        data-has-data-tab-error={String(!!errorMessage)}
      >
        {/* The real button, wired like ControlPanelsContainer wires it. It is
            never in the loading state here: mounting queues a query and no
            chart panel exists to resolve it, so the store stays 'loading'.
            The stop path is therefore unreachable and its props are inert. */}
        <RunQueryButton
          onQuery={onQuery}
          onStop={() => undefined}
          errorMessage={buttonErrorMessage || errorMessage}
          loading={false}
          isNewChart={false}
          canStopQuery={false}
          chartIsStale={!!chartIsStale}
        />
        {message && (
          <>
            <button type="button" data-test="query-error-tooltip-trigger">
              !
            </button>
            <div role="tooltip">{message}</div>
          </>
        )}
      </div>
    );
  },
}));

jest.mock('../DatasourcePanel', () => ({
  __esModule: true,
  default: () => <div data-test="datasource-panel" />,
}));

jest.mock('../ExploreChartHeader', () => ({
  __esModule: true,
  default: () => <div data-test="explore-chart-header" />,
}));

jest.mock('../SaveModal', () => ({
  __esModule: true,
  default: () => <div data-test="save-modal" />,
}));

jest.mock('src/features/versionHistory/ExploreVersionHistory', () => ({
  __esModule: true,
  default: () => <aside data-test="version-history-panel" />,
}));

jest.mock('src/features/versionHistory/ChartVersionPreview', () => ({
  __esModule: true,
  default: () => <div data-test="chart-version-preview" />,
}));

jest.mock('lodash', () => {
  const debounce = <T extends (...args: never[]) => unknown>(func: T) => {
    const debounced = (...args: Parameters<T>) => func(...args);
    debounced.cancel = jest.fn();
    debounced.flush = jest.fn();
    return debounced;
  };

  return {
    __esModule: true,
    ...jest.requireActual('lodash'),
    debounce,
  };
});

jest.mock('lodash/debounce', () => ({
  __esModule: true,
  default: <T extends (...args: never[]) => unknown>(func: T) => {
    const debounced = (...args: Parameters<T>) => func(...args);
    debounced.cancel = jest.fn();
    debounced.flush = jest.fn();
    return debounced;
  },
}));

fetchMock.post('glob:*/api/v1/explore/form_data*', { key: KEY });
fetchMock.put('glob:*/api/v1/explore/form_data*', { key: KEY });
fetchMock.get('glob:*/api/v1/explore/form_data*', {});
fetchMock.get('glob:*/api/v1/chart/favorite_status*', {
  result: [{ value: true }],
});
fetchMock.get('glob:*/api/v1/chart/*', {
  result: {},
});

const defaultPath = '/explore/';

afterEach(() => {
  fetchMock.clearHistory();
  jest.restoreAllMocks();
});

const renderWithRouter = ({
  search = '',
  overridePathname,
  initialState = reduxState,
  store,
  history: existingHistory,
}: {
  search?: string;
  overridePathname?: string;
  initialState?: object;
  store?: Store;
  history?: ReturnType<typeof createMemoryHistory>;
} = {}) => {
  const path = overridePathname ?? defaultPath;
  jest.spyOn(window, 'location', 'get').mockReturnValue({
    pathname: path,
    search,
  } as Location);
  const history =
    existingHistory ??
    createMemoryHistory({ initialEntries: [`${path}${search}`] });
  const result = render(
    <Router history={history}>
      <Route>
        <ExploreViewContainer />
      </Route>
    </Router>,
    { useRedux: true, useDnd: true, initialState, store },
  );
  return { ...result, history };
};

test('fetches datasource metadata when the datasource changes', async () => {
  const datasourceKey = '2__table';
  const initialState = {
    ...reduxState,
    explore: {
      ...reduxState.explore,
      form_data: {
        datasource: '1__table',
        viz_type: VizType.Table,
        metrics: [],
      },
    },
  };
  fetchMock.get(
    `glob:*/fetch_datasource_metadata?datasourceKey=${datasourceKey}`,
    {
      id: 2,
      type: 'table',
      columns: [],
      metrics: [],
    },
  );
  const store = createStore(initialState, reducerIndex);
  renderWithRouter({ initialState, store: store as Store });

  act(() => {
    store.dispatch(
      exploreActions.setControlValue('datasource', datasourceKey, []),
    );
  });

  await waitFor(() =>
    expect(
      fetchMock.callHistory.called(
        `glob:*/fetch_datasource_metadata?datasourceKey=${datasourceKey}`,
      ),
    ).toBe(true),
  );
});

test('shows an error when fetching datasource metadata fails', async () => {
  const datasourceKey = '3__table';
  const initialState = {
    ...reduxState,
    explore: {
      ...reduxState.explore,
      form_data: {
        datasource: '1__table',
        viz_type: VizType.Table,
        metrics: [],
      },
    },
  };
  fetchMock.get(
    `glob:*/fetch_datasource_metadata?datasourceKey=${datasourceKey}`,
    500,
  );
  const store = createStore(initialState, reducerIndex);
  renderWithRouter({ initialState, store: store as Store });

  act(() => {
    store.dispatch(
      exploreActions.setControlValue('datasource', datasourceKey, []),
    );
  });

  await waitFor(() =>
    expect(
      (
        store.getState() as unknown as {
          messageToasts: { text: string }[];
        }
      ).messageToasts,
    ).toEqual(
      expect.arrayContaining([
        expect.objectContaining({
          text: 'Failed to load datasource metadata',
        }),
      ]),
    ),
  );
});

test('generates a new form_data param when none is available', async () => {
  getChartMetadataRegistry().registerValue(
    'table',
    new ChartMetadata({
      name: 'fake table',
      thumbnail: '.png',
    }),
  );
  const history = createMemoryHistory({ initialEntries: [defaultPath] });
  const replaceSpy = jest.spyOn(history, 'replace');
  renderWithRouter({ history });
  await waitFor(() => {
    expect(replaceSpy).toHaveBeenCalledWith(
      expect.stringMatching('form_data_key'),
      expect.anything(),
    );
    expect(replaceSpy).toHaveBeenCalledWith(
      expect.stringMatching('datasource_id'),
      expect.anything(),
    );
  });
  replaceSpy.mockRestore();
});

// Mirrors production: hydrateExplore seeds `explore.standalone` from
// getUrlParam(URL_PARAMS.standalone), so it holds the coerced numeric mode ('true'
// arrives as 1) or null. Deriving it from the same search string here keeps the
// fixture honest instead of hardcoding a boolean the app never stores.
const standaloneState = (search: string) => ({
  search,
  initialState: {
    ...reduxState,
    explore: {
      ...reduxState.explore,
      standalone: getUrlParam(URL_PARAMS.standalone, search),
    },
  },
});

test('renders chart in standalone mode', () => {
  const { queryByTestId } = renderWithRouter(standaloneState('?standalone=1'));
  expect(queryByTestId('standalone-app')).toBeInTheDocument();
});

test('preserves legacy standalone=true as chart-only mode', () => {
  // Backwards compatibility for links created before numeric modes existed.
  // `standalone` is declared a number param, so getUrlParam maps 'true' to 1;
  // the backend also still treats 'true' as standalone. Old bookmarks, embeds
  // and report URLs must keep rendering chart-only rather than the full editor.
  const { queryByTestId } = renderWithRouter(
    standaloneState('?standalone=true'),
  );
  expect(queryByTestId('standalone-app')).toBeInTheDocument();
});

test('renders chart-only for report captures (standalone=3)', () => {
  // ChartStandaloneMode.REPORT. Report and thumbnail captures must stay
  // chart-only; 3 is also what the backend's truthiness check accepts, so this
  // doubles as coverage for any value it allows that is not the mode 2 opt-in.
  const { queryByTestId } = renderWithRouter(standaloneState('?standalone=3'));
  expect(queryByTestId('standalone-app')).toBeInTheDocument();
});

test('renders full editor in standalone=2 mode (hide nav, show controls)', () => {
  const { queryByTestId } = renderWithRouter(standaloneState('?standalone=2'));
  expect(queryByTestId('standalone-app')).not.toBeInTheDocument();
  // Positive assertion on the mode-2 marker: without it this test would also
  // pass for mode 0, since both render the editor.
  expect(queryByTestId('explore-chart-panel-hide-nav')).toBeInTheDocument();
});

test('renders the normal editor when standalone is absent', () => {
  const { queryByTestId } = renderWithRouter({ search: '' });
  expect(queryByTestId('explore-chart-panel')).toBeInTheDocument();
  expect(queryByTestId('standalone-app')).not.toBeInTheDocument();
  expect(queryByTestId('explore-chart-panel-hide-nav')).not.toBeInTheDocument();
});

test('generates a form_data param with datasource_id when mounting with existing key', async () => {
  const history = createMemoryHistory({
    initialEntries: [`${defaultPath}${SEARCH}`],
  });
  const replaceSpy = jest.spyOn(history, 'replace');
  renderWithRouter({ search: SEARCH, history });
  await waitFor(() =>
    expect(replaceSpy).toHaveBeenCalledWith(
      expect.stringMatching('datasource_id'),
      expect.anything(),
    ),
  );
  replaceSpy.mockRestore();
});

test('reuses the same form_data param when updating', async () => {
  getChartControlPanelRegistry().registerValue('table', {
    controlPanelSections: [],
  });
  const history = createMemoryHistory({
    initialEntries: [`${defaultPath}${SEARCH}`],
  });
  const replaceSpy = jest.spyOn(history, 'replace');
  renderWithRouter({ search: SEARCH, history });
  await waitFor(() => expect(replaceSpy).toHaveBeenCalled());
  const previousCall = replaceSpy.mock.calls[replaceSpy.mock.calls.length - 1];
  const previousCallCount = replaceSpy.mock.calls.length;
  await userEvent.click(screen.getByText('Update chart'));
  await waitFor(() =>
    expect(replaceSpy.mock.calls.length).toBeGreaterThan(previousCallCount),
  );
  expect(replaceSpy.mock.calls[replaceSpy.mock.calls.length - 1]).toEqual(
    previousCall,
  );
  replaceSpy.mockRestore();
  getChartControlPanelRegistry().remove('table');
});

test('pushes a history entry when the chart changed, so Back undoes it', async () => {
  getChartControlPanelRegistry().registerValue('table', {
    controlPanelSections: [],
  });
  const initialState = {
    ...reduxState,
    explore: {
      ...reduxState.explore,
      form_data: {
        datasource: '1__table',
        viz_type: VizType.Table,
        metrics: [],
      },
      controls: { ...reduxState.explore.controls, row_limit: { value: 100 } },
    },
  };
  const store = createStore(initialState, reducerIndex);
  const history = createMemoryHistory({
    initialEntries: [`${defaultPath}${SEARCH}`],
  });
  const pushSpy = jest.spyOn(history, 'push');
  renderWithRouter({
    search: SEARCH,
    history,
    initialState,
    store: store as Store,
  });
  // the entry Back should return to
  await waitFor(() =>
    expect(history.location.state).toEqual(
      expect.objectContaining({ row_limit: 100 }),
    ),
  );
  act(() => {
    store.dispatch(exploreActions.setControlValue('row_limit', 200));
  });
  await userEvent.click(screen.getByText('Update chart'));
  await waitFor(() =>
    expect(pushSpy).toHaveBeenCalledWith(
      expect.stringMatching('form_data_key'),
      // the chart id is stamped on, the controls don't produce one
      expect.objectContaining({ row_limit: 200, slice_id: 1 }),
    ),
  );
  pushSpy.mockRestore();
  getChartControlPanelRegistry().remove('table');
});

const renderWithMemoryRouter = ({
  initialState,
  store,
}: {
  initialState: object;
  store: Store;
}) => {
  // MemoryRouter builds the history react-router itself ships, the one Explore
  // sees at runtime - the top-level `history` package is a different major
  let routerHistory: RouteComponentProps['history'] | undefined;
  const result = render(
    <MemoryRouter initialEntries={[`${defaultPath}${SEARCH}`]}>
      <Route
        render={({ history }) => {
          routerHistory ??= history;
          return <ExploreViewContainer />;
        }}
      />
    </MemoryRouter>,
    { useRedux: true, useDnd: true, initialState, store },
  );
  return {
    ...result,
    routerHistory: routerHistory as RouteComponentProps['history'],
  };
};

test('restores the state of a popped entry without leaving the chart stale', async () => {
  getChartControlPanelRegistry().registerValue('table', {
    controlPanelSections: [
      { label: 'Options', expanded: true, controlSetRows: [['row_limit']] },
    ],
  });
  const initialState = {
    ...reduxState,
    explore: {
      ...reduxState.explore,
      form_data: {
        datasource: '1__table',
        viz_type: VizType.Table,
        metrics: [],
      },
      controls: { ...reduxState.explore.controls, row_limit: { value: 100 } },
    },
  };
  const store = createStore(initialState, reducerIndex);
  const { routerHistory } = renderWithMemoryRouter({
    initialState,
    store: store as Store,
  });
  await waitFor(() =>
    expect(routerHistory.location.state).toEqual(
      expect.objectContaining({ row_limit: 100 }),
    ),
  );
  act(() => {
    store.dispatch(exploreActions.setControlValue('row_limit', 200));
  });
  expect(screen.getByTestId('control-panels-container')).toHaveAttribute(
    'data-stale',
    'true',
  );
  await userEvent.click(screen.getByText('Update chart'));
  await waitFor(() =>
    expect(routerHistory.location.state).toEqual(
      expect.objectContaining({ row_limit: 200 }),
    ),
  );

  act(() => {
    routerHistory.goBack();
  });
  await waitFor(() =>
    expect(screen.getByTestId('control-panels-container')).toHaveAttribute(
      'data-stale',
      'false',
    ),
  );
  getChartControlPanelRegistry().remove('table');
});

test('doesnt push an entry for the state a popped entry restored', async () => {
  getChartControlPanelRegistry().registerValue('table', {
    controlPanelSections: [
      { label: 'Options', expanded: true, controlSetRows: [['y_axis_format']] },
    ],
  });
  const initialState = {
    ...reduxState,
    explore: {
      ...reduxState.explore,
      form_data: {
        datasource: '1__table',
        viz_type: VizType.Table,
        metrics: [],
      },
      controls: {
        ...reduxState.explore.controls,
        y_axis_format: { value: ',d', renderTrigger: true },
      },
    },
  };
  const store = createStore(initialState, reducerIndex);
  const { routerHistory } = renderWithMemoryRouter({
    initialState,
    store: store as Store,
  });
  await waitFor(() =>
    expect(routerHistory.location.state).toEqual(
      expect.objectContaining({ y_axis_format: ',d' }),
    ),
  );
  const pushSpy = jest.spyOn(routerHistory, 'push');
  // a render-trigger change gets its own entry
  act(() => {
    store.dispatch(exploreActions.setControlValue('y_axis_format', '.2f'));
  });
  await waitFor(() => expect(pushSpy).toHaveBeenCalledTimes(1));

  act(() => {
    routerHistory.goBack();
  });
  await waitFor(() =>
    expect(routerHistory.location.state).toEqual(
      expect.objectContaining({ y_axis_format: ',d' }),
    ),
  );
  expect(pushSpy).toHaveBeenCalledTimes(1);
  pushSpy.mockRestore();
  getChartControlPanelRegistry().remove('table');
});

test('doesnt call replace when pathname is not /explore', async () => {
  getChartMetadataRegistry().registerValue(
    'table',
    new ChartMetadata({
      name: 'fake table',
      thumbnail: '.png',
    }),
  );
  const history = createMemoryHistory({ initialEntries: ['/dashboard'] });
  const replaceSpy = jest.spyOn(history, 'replace');
  renderWithRouter({ overridePathname: '/dashboard', history });
  expect(replaceSpy).not.toHaveBeenCalled();
  replaceSpy.mockRestore();
});

test('preserves unknown parameters', async () => {
  const unknownParam = 'test=123';
  const history = createMemoryHistory({
    initialEntries: [`${defaultPath}${SEARCH}&${unknownParam}`],
  });
  const replaceSpy = jest.spyOn(history, 'replace');
  renderWithRouter({ search: `${SEARCH}&${unknownParam}`, history });
  await waitFor(() =>
    expect(replaceSpy).toHaveBeenCalledWith(
      expect.stringMatching(unknownParam),
      expect.anything(),
    ),
  );
  replaceSpy.mockRestore();
});

test('retains query mode requirements when query_mode is enabled', async () => {
  const customState = {
    ...reduxState,
    explore: {
      ...reduxState.explore,
      controls: {
        ...reduxState.explore.controls,
        query_mode: { value: 'raw' },
        optional_key1: { value: 'value1' },
        all_columns: { value: ['all_columns'] },
        groupby: { value: ['groupby'] },
      },
      hiddenFormData: {
        all_columns: ['all_columns'],
        groupby: ['groupby'],
        optional_key1: 'value1',
      },
    },
  };

  renderWithRouter({ initialState: customState });

  await waitFor(() => {
    const formDataEndpointCalls = fetchMock.callHistory.calls(
      /api\/v1\/explore\/form_data/,
    );
    expect(formDataEndpointCalls.length).toBeGreaterThan(0);
  });
  const formDataEndpointCalls = fetchMock.callHistory.calls(
    /api\/v1\/explore\/form_data/,
  );
  const lastCall = formDataEndpointCalls[formDataEndpointCalls.length - 1];

  const body = JSON.parse(lastCall.options?.body as string);
  const formData = JSON.parse(body.form_data);

  const queryModeFields = Object.keys(
    customState.explore.hiddenFormData,
  ).filter(key => QUERY_MODE_REQUISITES.has(key));

  queryModeFields.forEach(key => {
    expect(formData[key]).toBeDefined();
  });
  expect(formData.optional_key1).toBeUndefined();
});

test('does omit hiddenFormData when query_mode is not enabled', async () => {
  const customState = {
    ...reduxState,
    explore: {
      ...reduxState.explore,
      controls: {
        ...reduxState.explore.controls,
        optional_key1: { value: 'value1' },
        all_columns: { value: ['all_columns'] },
        groupby: { value: ['groupby'] },
      },
      hiddenFormData: {
        all_columns: ['all_columns'],
        groupby: ['groupby'],
        optional_key1: 'value1',
      },
    },
  };

  renderWithRouter({ initialState: customState });

  await waitFor(() => {
    const formDataEndpointCalls = fetchMock.callHistory.calls(
      /api\/v1\/explore\/form_data/,
    );
    expect(formDataEndpointCalls.length).toBeGreaterThan(0);
  });
  const formDataEndpointCalls = fetchMock.callHistory.calls(
    /api\/v1\/explore\/form_data/,
  );
  const lastCall = formDataEndpointCalls[formDataEndpointCalls.length - 1];

  const body = JSON.parse(lastCall.options?.body as string);
  const formData = JSON.parse(body.form_data);

  Object.keys(customState.explore.hiddenFormData).forEach(key => {
    expect(formData[key]).toBeUndefined();
  });
});

// Component tests for the errorMessage behavior
test('does not show error indicator when no controls have validation errors', async () => {
  getChartControlPanelRegistry().registerValue('table', {
    controlPanelSections: [],
  });
  const customState = {
    ...reduxState,
    explore: {
      ...reduxState.explore,
      controls: {
        ...reduxState.explore.controls,
        metric: { value: 'count', label: 'Metric' },
        groupby: { value: ['category'], label: 'Group by' },
      },
    },
  };

  renderWithRouter({ initialState: customState });

  await waitFor(() => {
    const errorIndicator = screen.queryByTestId('query-error-tooltip-trigger');
    expect(errorIndicator).not.toBeInTheDocument();
  });
});

test('shows error indicator when controls have validation errors', async () => {
  getChartControlPanelRegistry().registerValue('table', {
    controlPanelSections: [],
  });
  const customState = {
    ...reduxState,
    explore: {
      ...reduxState.explore,
      controls: {
        ...reduxState.explore.controls,
        metric: {
          value: '',
          label: 'Metric',
          validationErrors: ['Metric is required'],
        },
      },
    },
  };

  renderWithRouter({ initialState: customState });

  const errorIndicator = await screen.findByTestId(
    'query-error-tooltip-trigger',
  );

  await userEvent.hover(errorIndicator);

  const tooltip = await screen.findByRole('tooltip');
  expect(tooltip).toBeInTheDocument();

  const errorMessage = await screen.findByText(/Metric is required/);
  expect(errorMessage).toBeInTheDocument();
});

test('shows error indicator for multiple controls with validation errors', async () => {
  getChartControlPanelRegistry().registerValue('table', {
    controlPanelSections: [],
  });
  const customState = {
    ...reduxState,
    explore: {
      ...reduxState.explore,
      controls: {
        ...reduxState.explore.controls,
        metric: {
          value: '',
          label: 'Metric',
          validationErrors: ['Field is required'],
        },
        groupby: {
          value: [],
          label: 'Group by',
          validationErrors: ['Field is required'],
        },
      },
    },
  };

  renderWithRouter({ initialState: customState });

  const errorIndicator = await screen.findByTestId(
    'query-error-tooltip-trigger',
  );

  await userEvent.hover(errorIndicator);

  const tooltip = await screen.findByRole('tooltip');
  expect(tooltip).toBeInTheDocument();

  expect(await screen.findByText(/Field is required/)).toBeInTheDocument();
});

test('shows error indicator for control with multiple validation errors', async () => {
  getChartControlPanelRegistry().registerValue('table', {
    controlPanelSections: [],
  });
  const customState = {
    ...reduxState,
    explore: {
      ...reduxState.explore,
      controls: {
        ...reduxState.explore.controls,
        metric: {
          value: '',
          label: 'Metric',
          validationErrors: ['Field is required', 'Invalid format'],
        },
      },
    },
  };

  renderWithRouter({ initialState: customState });

  const errorIndicator = await screen.findByTestId(
    'query-error-tooltip-trigger',
  );

  await userEvent.hover(errorIndicator);

  const tooltip = await screen.findByRole('tooltip');
  expect(tooltip).toBeInTheDocument();

  expect(await screen.findByText(/Field is required/)).toBeInTheDocument();
  expect(await screen.findByText(/Invalid format/)).toBeInTheDocument();
});

test('shows error indicator with function labels', async () => {
  getChartControlPanelRegistry().registerValue('table', {
    controlPanelSections: [],
  });
  // Ensure the explore state passed to the label function contains the expected property
  const customState = {
    ...reduxState,
    explore: {
      ...reduxState.explore,
      someState: 'test',
      controls: {
        ...reduxState.explore.controls,
        metric: {
          value: '',
          label: (exploreState: { someState: string }) =>
            `Dynamic Metric (${exploreState.someState})`,
          validationErrors: ['Metric is required'],
        },
      },
    },
  };

  renderWithRouter({ initialState: customState });

  const errorIndicator = await screen.findByTestId(
    'query-error-tooltip-trigger',
  );

  await userEvent.hover(errorIndicator);

  const tooltip = await screen.findByRole('tooltip');
  expect(tooltip).toBeInTheDocument();

  expect(await screen.findByText(/Metric is required/)).toBeInTheDocument();
});

const renderAfterInitialQuery = async (initialState: object) => {
  const triggerQuerySpy = jest.spyOn(chartActions, 'triggerQuery');
  const store = createStore(initialState, reducerIndex);
  renderWithRouter({ initialState, store: store as Store });
  // the mocked chart panel queries on mount; finish it like a real chart would
  await waitFor(() => expect(triggerQuerySpy).toHaveBeenCalled());
  act(() => {
    store.dispatch(chartActions.chartUpdateSucceeded([], 1));
  });
  triggerQuerySpy.mockClear();
  return { store, triggerQuerySpy };
};

test('Ctrl+Enter runs the query when controls are valid', async () => {
  const { triggerQuerySpy } = await renderAfterInitialQuery(reduxState);

  await userEvent.keyboard('{Control>}{Enter}{/Control}');

  expect(triggerQuerySpy).toHaveBeenCalledWith(true, 1);
});

test('Cmd+Enter runs the query when controls are valid', async () => {
  const { triggerQuerySpy } = await renderAfterInitialQuery(reduxState);

  await userEvent.keyboard('{Meta>}{Enter}{/Meta}');

  expect(triggerQuerySpy).toHaveBeenCalledWith(true, 1);
});

test('Ctrl/Cmd+Enter does not run the query when controls have validation errors', async () => {
  const { triggerQuerySpy } = await renderAfterInitialQuery({
    ...reduxState,
    explore: {
      ...reduxState.explore,
      controls: {
        ...reduxState.explore.controls,
        metric: {
          value: '',
          label: 'Metric',
          validationErrors: ['Metric is required'],
        },
      },
    },
  });

  await userEvent.keyboard('{Control>}{Enter}{/Control}');
  await userEvent.keyboard('{Meta>}{Enter}{/Meta}');

  expect(triggerQuerySpy).not.toHaveBeenCalled();
});

test('Ctrl/Cmd+Enter does not run the query while the chart is loading', async () => {
  const { store, triggerQuerySpy } = await renderAfterInitialQuery(reduxState);
  act(() => {
    store.dispatch(
      chartActions.chartUpdateStarted(
        new AbortController(),
        reduxState.charts[1].latestQueryFormData,
        1,
      ),
    );
  });

  await userEvent.keyboard('{Control>}{Enter}{/Control}');
  await userEvent.keyboard('{Meta>}{Enter}{/Meta}');

  expect(triggerQuerySpy).not.toHaveBeenCalled();
});

function setupTableChartControlPanel() {
  getChartControlPanelRegistry().registerValue('table', {
    controlPanelSections: [],
  });
}

test('automatic axis title margin adjustment sets X axis margin to 30 when title is added', async () => {
  setupTableChartControlPanel();
  try {
    const setControlValueSpy = jest.spyOn(exploreActions, 'setControlValue');

    const initialState = {
      ...reduxState,
      explore: {
        ...reduxState.explore,
        form_data: {
          datasource: '1__table',
          viz_type: VizType.Table,
          metrics: [],
        },
        controls: {
          ...reduxState.explore.controls,
          x_axis_title: { value: '' },
          x_axis_title_margin: { value: 0 },
        },
      },
    };

    const store = createStore(initialState, reducerIndex);
    renderWithRouter({ initialState, store: store as Store });

    // Clear any calls from initial render
    setControlValueSpy.mockClear();

    // Simulate title being added by dispatching action
    store.dispatch(
      exploreActions.setControlValue('x_axis_title', 'X Axis Label'),
    );

    await waitFor(() => {
      expect(setControlValueSpy).toHaveBeenCalledWith(
        'x_axis_title_margin',
        30,
        undefined,
        { programmatic: true },
      );
    });
  } finally {
    getChartControlPanelRegistry().remove('table');
    jest.restoreAllMocks();
  }
});

test('automatic axis title margin adjustment sets Y axis margin to 30 when title is added', async () => {
  setupTableChartControlPanel();
  try {
    const setControlValueSpy = jest.spyOn(exploreActions, 'setControlValue');

    const initialState = {
      ...reduxState,
      explore: {
        ...reduxState.explore,
        form_data: {
          datasource: '1__table',
          viz_type: VizType.Table,
          metrics: [],
        },
        controls: {
          ...reduxState.explore.controls,
          y_axis_title: { value: '' },
          y_axis_title_margin: { value: 0 },
        },
      },
    };

    const store = createStore(initialState, reducerIndex);
    renderWithRouter({ initialState, store: store as Store });

    // Clear any calls from initial render
    setControlValueSpy.mockClear();

    // Simulate title being added by dispatching action
    store.dispatch(
      exploreActions.setControlValue('y_axis_title', 'Y Axis Label'),
    );

    await waitFor(() => {
      expect(setControlValueSpy).toHaveBeenCalledWith(
        'y_axis_title_margin',
        30,
        undefined,
        { programmatic: true },
      );
    });
  } finally {
    getChartControlPanelRegistry().remove('table');
    jest.restoreAllMocks();
  }
});

test('automatic axis title margin adjustment resets X axis margin to 0 when title is removed', async () => {
  setupTableChartControlPanel();
  try {
    const setControlValueSpy = jest.spyOn(exploreActions, 'setControlValue');

    const initialState = {
      ...reduxState,
      explore: {
        ...reduxState.explore,
        form_data: {
          datasource: '1__table',
          viz_type: VizType.Table,
          metrics: [],
        },
        controls: {
          ...reduxState.explore.controls,
          x_axis_title: { value: 'X Axis Label' },
          x_axis_title_margin: { value: 30 }, // or any non-zero value
        },
      },
    };

    const store = createStore(initialState, reducerIndex);
    renderWithRouter({ initialState, store: store as Store });

    // Clear any calls from initial render
    setControlValueSpy.mockClear();

    // Simulate title being removed by dispatching action
    store.dispatch(exploreActions.setControlValue('x_axis_title', ''));

    await waitFor(() => {
      expect(setControlValueSpy).toHaveBeenCalledWith(
        'x_axis_title_margin',
        0,
        undefined,
        { programmatic: true },
      );
    });
  } finally {
    getChartControlPanelRegistry().remove('table');
    jest.restoreAllMocks();
  }
});

test('automatic axis title margin adjustment resets Y axis margin to 0 when title is removed', async () => {
  setupTableChartControlPanel();
  try {
    const setControlValueSpy = jest.spyOn(exploreActions, 'setControlValue');

    const initialState = {
      ...reduxState,
      explore: {
        ...reduxState.explore,
        form_data: {
          datasource: '1__table',
          viz_type: VizType.Table,
          metrics: [],
        },
        controls: {
          ...reduxState.explore.controls,
          y_axis_title: { value: 'Y Axis Label' },
          y_axis_title_margin: { value: 30 },
        },
      },
    };

    const store = createStore(initialState, reducerIndex);
    renderWithRouter({ initialState, store: store as Store });

    // Clear any calls from initial render
    setControlValueSpy.mockClear();

    // Simulate title being removed by dispatching action
    store.dispatch(exploreActions.setControlValue('y_axis_title', ''));

    await waitFor(() => {
      expect(setControlValueSpy).toHaveBeenCalledWith(
        'y_axis_title_margin',
        0,
        undefined,
        { programmatic: true },
      );
    });
  } finally {
    getChartControlPanelRegistry().remove('table');
    jest.restoreAllMocks();
  }
});

test('automatic axis title margin adjustment does not change X axis margin when title is added but margin is already non-zero', async () => {
  setupTableChartControlPanel();
  try {
    const setControlValueSpy = jest.spyOn(exploreActions, 'setControlValue');

    const initialState = {
      ...reduxState,
      explore: {
        ...reduxState.explore,
        form_data: {
          datasource: '1__table',
          viz_type: VizType.Table,
          metrics: [],
        },
        controls: {
          ...reduxState.explore.controls,
          x_axis_title: { value: '' },
          x_axis_title_margin: { value: 50 },
        },
      },
    };

    const store = createStore(initialState, reducerIndex);
    renderWithRouter({ initialState, store: store as Store });

    // Clear any calls from initial render
    setControlValueSpy.mockClear();

    // Simulate title being added by dispatching action
    store.dispatch(
      exploreActions.setControlValue('x_axis_title', 'X Axis Label'),
    );

    // Wait a bit to ensure useEffect has run
    await waitFor(() => {
      expect(
        screen.queryByTestId('query-error-tooltip-trigger'),
      ).not.toBeInTheDocument();
    });

    // Should NOT call setControlValue since margin is already non-zero
    expect(setControlValueSpy).not.toHaveBeenCalledWith(
      'x_axis_title_margin',
      expect.any(Number),
    );
  } finally {
    getChartControlPanelRegistry().remove('table');
    jest.restoreAllMocks();
  }
});

test('automatic axis title margin adjustment changes X axis margin when title is added and margin is less than 30', async () => {
  setupTableChartControlPanel();
  try {
    const setControlValueSpy = jest.spyOn(exploreActions, 'setControlValue');

    const initialState = {
      ...reduxState,
      explore: {
        ...reduxState.explore,
        form_data: {
          datasource: '1__table',
          viz_type: VizType.Table,
          metrics: [],
        },
        controls: {
          ...reduxState.explore.controls,
          x_axis_title: { value: '' },
          x_axis_title_margin: { value: 20 },
        },
      },
    };

    const store = createStore(initialState, reducerIndex);
    renderWithRouter({ initialState, store: store as Store });

    // Clear any calls from initial render
    setControlValueSpy.mockClear();

    // Simulate title being added by dispatching action
    store.dispatch(
      exploreActions.setControlValue('x_axis_title', 'X Axis Label'),
    );

    // Should call setControlValue since margin is less than 30, once the
    // debounced margin effect settles
    await waitFor(() => {
      expect(setControlValueSpy).toHaveBeenCalledWith(
        'x_axis_title_margin',
        30,
        undefined,
        { programmatic: true },
      );
    });
  } finally {
    getChartControlPanelRegistry().remove('table');
    jest.restoreAllMocks();
  }
});

test('automatic axis title margin adjustment does not change Y axis margin when title is added but margin is already non-zero', async () => {
  setupTableChartControlPanel();
  try {
    const setControlValueSpy = jest.spyOn(exploreActions, 'setControlValue');

    const initialState = {
      ...reduxState,
      explore: {
        ...reduxState.explore,
        form_data: {
          datasource: '1__table',
          viz_type: VizType.Table,
          metrics: [],
        },
        controls: {
          ...reduxState.explore.controls,
          y_axis_title: { value: '' },
          y_axis_title_margin: { value: 50 },
        },
      },
    };

    const store = createStore(initialState, reducerIndex);
    renderWithRouter({ initialState, store: store as Store });

    // Clear any calls from initial render
    setControlValueSpy.mockClear();

    // Simulate title being added by dispatching action
    store.dispatch(
      exploreActions.setControlValue('y_axis_title', 'Y Axis Label'),
    );

    // Wait a bit to ensure useEffect has run
    await waitFor(() => {
      expect(
        screen.queryByTestId('query-error-tooltip-trigger'),
      ).not.toBeInTheDocument();
    });

    // Should NOT call setControlValue since margin is already non-zero
    expect(setControlValueSpy).not.toHaveBeenCalledWith(
      'y_axis_title_margin',
      expect.any(Number),
    );
  } finally {
    getChartControlPanelRegistry().remove('table');
    jest.restoreAllMocks();
  }
});

test('automatic axis title margin adjustment changes Y axis margin when title is added and margin is less than 30', async () => {
  setupTableChartControlPanel();
  try {
    const setControlValueSpy = jest.spyOn(exploreActions, 'setControlValue');

    const initialState = {
      ...reduxState,
      explore: {
        ...reduxState.explore,
        form_data: {
          datasource: '1__table',
          viz_type: VizType.Table,
          metrics: [],
        },
        controls: {
          ...reduxState.explore.controls,
          y_axis_title: { value: '' },
          y_axis_title_margin: { value: 20 },
        },
      },
    };

    const store = createStore(initialState, reducerIndex);
    renderWithRouter({ initialState, store: store as Store });

    // Clear any calls from initial render
    setControlValueSpy.mockClear();

    // Simulate title being added by dispatching action
    store.dispatch(
      exploreActions.setControlValue('y_axis_title', 'Y Axis Label'),
    );

    // Should call setControlValue since margin is less than 30, once the
    // debounced margin effect settles
    await waitFor(() => {
      expect(setControlValueSpy).toHaveBeenCalledWith(
        'y_axis_title_margin',
        30,
        undefined,
        { programmatic: true },
      );
    });
  } finally {
    getChartControlPanelRegistry().remove('table');
    jest.restoreAllMocks();
  }
});

test('automatic axis title margin adjustment handles both X and Y axis titles being set simultaneously', async () => {
  setupTableChartControlPanel();
  try {
    const setControlValueSpy = jest.spyOn(exploreActions, 'setControlValue');

    const initialState = {
      ...reduxState,
      explore: {
        ...reduxState.explore,
        form_data: {
          datasource: '1__table',
          viz_type: VizType.Table,
          metrics: [],
        },
        controls: {
          ...reduxState.explore.controls,
          x_axis_title: { value: '' },
          x_axis_title_margin: { value: 0 },
          y_axis_title: { value: '' },
          y_axis_title_margin: { value: 0 },
        },
      },
    };

    const store = createStore(initialState, reducerIndex);
    renderWithRouter({ initialState, store: store as Store });

    // Clear any calls from initial render
    setControlValueSpy.mockClear();

    // Simulate both titles being added simultaneously
    store.dispatch(
      exploreActions.setControlValue('x_axis_title', 'X Axis Label'),
    );
    store.dispatch(
      exploreActions.setControlValue('y_axis_title', 'Y Axis Label'),
    );

    await waitFor(() => {
      expect(setControlValueSpy).toHaveBeenCalledWith(
        'x_axis_title_margin',
        30,
        undefined,
        { programmatic: true },
      );
      expect(setControlValueSpy).toHaveBeenCalledWith(
        'y_axis_title_margin',
        30,
        undefined,
        { programmatic: true },
      );
    });
  } finally {
    getChartControlPanelRegistry().remove('table');
    jest.restoreAllMocks();
  }
});

const getChart = (store: Store) =>
  (
    store.getState() as {
      charts: Record<number, { triggerQuery?: boolean }>;
    }
  ).charts[1];

// Renders the explore view, finishes the chart load that mounting starts and
// clears the query it queues, so a test can tell whether its own interaction
// queues one again.
const renderWithClearedQuery = async () => {
  const store = createStore(reduxState, reducerIndex);
  renderWithRouter({ initialState: reduxState, store: store as Store });
  await screen.findByTestId('control-panels-container');
  act(() => {
    store.dispatch(chartActions.chartUpdateSucceeded([], 1));
    store.dispatch(chartActions.triggerQuery(false, 1));
  });
  return store as Store;
};

test.each([
  ['Enter without a modifier', '{Enter}'],
  ['Ctrl with another key', '{Control>}a{/Control}'],
])('%s does not queue the chart query', async (_, keys) => {
  setupTableChartControlPanel();
  try {
    const store = await renderWithClearedQuery();

    await userEvent.keyboard(keys);

    expect(getChart(store).triggerQuery).toBe(false);
  } finally {
    getChartControlPanelRegistry().remove('table');
  }
});

const stateWithControls = (controls: object) => ({
  ...reduxState,
  explore: {
    ...reduxState.explore,
    controls: { ...reduxState.explore.controls, ...controls },
  },
});

test('keeps the Run button enabled when no control has validation errors', async () => {
  setupTableChartControlPanel();
  try {
    renderWithRouter({
      initialState: stateWithControls({
        metric: { value: 'count', label: 'Metric' },
      }),
    });

    const panel = await screen.findByTestId('control-panels-container');
    expect(panel).toHaveAttribute('data-has-button-error', 'false');
    expect(screen.getByRole('button', { name: 'Update chart' })).toBeEnabled();
  } finally {
    getChartControlPanelRegistry().remove('table');
  }
});

test('disables the Run button and reports the error when a control fails validation', async () => {
  setupTableChartControlPanel();
  try {
    renderWithRouter({
      initialState: stateWithControls({
        metric: {
          value: '',
          label: 'Metric',
          validationErrors: ['Metric is required'],
        },
      }),
    });

    const panel = await screen.findByTestId('control-panels-container');
    expect(panel).toHaveAttribute('data-has-button-error', 'true');
    expect(panel).toHaveAttribute('data-has-data-tab-error', 'true');
    expect(screen.getByRole('button', { name: 'Update chart' })).toBeDisabled();
    expect(screen.getByRole('tooltip')).toHaveTextContent(
      'Control labeled Metric: Metric is required',
    );
  } finally {
    getChartControlPanelRegistry().remove('table');
  }
});

test('disables the Run button for a matrixify control error without flagging the Data tab', async () => {
  setupTableChartControlPanel();
  try {
    renderWithRouter({
      initialState: stateWithControls({
        matrixify_rows: {
          value: '',
          label: 'Rows',
          tabOverride: 'matrixify',
          validationErrors: ['Rows are required'],
        },
      }),
    });

    const panel = await screen.findByTestId('control-panels-container');
    expect(panel).toHaveAttribute('data-has-button-error', 'true');
    expect(panel).toHaveAttribute('data-has-data-tab-error', 'false');
    expect(screen.getByRole('button', { name: 'Update chart' })).toBeDisabled();
  } finally {
    getChartControlPanelRegistry().remove('table');
  }
});

const tooltipState = (vizType: string, template = '') => ({
  ...reduxState,
  charts: {
    1: {
      ...reduxState.charts[1],
      latestQueryFormData: {
        ...reduxState.charts[1].latestQueryFormData,
        viz_type: vizType,
      },
    },
  },
  explore: {
    ...reduxState.explore,
    form_data: { datasource: '1__table', viz_type: vizType, metrics: [] },
    controls: {
      ...reduxState.explore.controls,
      viz_type: { value: vizType },
      tooltip_contents: { value: [] },
      tooltip_template: { value: template },
    },
  },
});

// Renders the container and returns a function that selects tooltip contents
// the way the control would and reports the template the container wrote back.
const renderTooltipChart = (vizType: string, template = '') => {
  getChartControlPanelRegistry().registerValue(vizType, {
    controlPanelSections: [],
  });
  const setControlValueSpy = jest.spyOn(exploreActions, 'setControlValue');
  const initialState = tooltipState(vizType, template);
  const store = createStore(initialState, reducerIndex);
  renderWithRouter({ initialState, store: store as Store });
  setControlValueSpy.mockClear();
  return {
    selectTooltipContents: (contents: unknown[]) => {
      act(() => {
        store.dispatch(
          exploreActions.setControlValue('tooltip_contents', contents),
        );
      });
    },
    templateWrites: () =>
      setControlValueSpy.mock.calls
        .filter(([controlName]) => controlName === 'tooltip_template')
        .map(([, value]) => value),
    storedTemplate: () =>
      ((store as Store).getState() as ExplorePageState).explore.controls
        .tooltip_template?.value,
    cleanup: () => getChartControlPanelRegistry().remove(vizType),
  };
};

test('appends a {{ field }} variable to the tooltip template for a selected column', () => {
  const chart = renderTooltipChart('deck_scatter');
  try {
    chart.selectTooltipContents([{ item_type: 'column', column_name: 'name' }]);

    expect(chart.templateWrites()).toEqual(['{{ name }}']);
    expect(chart.storedTemplate()).toBe('{{ name }}');
  } finally {
    chart.cleanup();
  }
});

test('appends after the existing tooltip template text', () => {
  const chart = renderTooltipChart('deck_scatter', 'Details:');
  try {
    chart.selectTooltipContents([{ item_type: 'column', column_name: 'name' }]);

    expect(chart.templateWrites()).toEqual(['Details: {{ name }}']);
    expect(chart.storedTemplate()).toBe('Details: {{ name }}');
  } finally {
    chart.cleanup();
  }
});

test('appends a limited variable for a column on an aggregated chart', () => {
  const chart = renderTooltipChart('heatmap');
  try {
    chart.selectTooltipContents([{ item_type: 'column', column_name: 'name' }]);

    expect(chart.templateWrites()).toEqual(['{{ limit name 10 }}']);
    expect(chart.storedTemplate()).toBe('{{ limit name 10 }}');
  } finally {
    chart.cleanup();
  }
});

test('appends a plain variable for a metric even on an aggregated chart', () => {
  const chart = renderTooltipChart('heatmap');
  try {
    chart.selectTooltipContents([
      { item_type: 'metric', metric_name: 'count' },
    ]);

    expect(chart.templateWrites()).toEqual(['{{ count }}']);
    expect(chart.storedTemplate()).toBe('{{ count }}');
  } finally {
    chart.cleanup();
  }
});

test('leaves the tooltip template alone when it already references the field', () => {
  const chart = renderTooltipChart('deck_scatter', 'Name: {{ name }}');
  try {
    chart.selectTooltipContents([{ item_type: 'column', column_name: 'name' }]);

    expect(chart.templateWrites()).toEqual([]);
    expect(chart.storedTemplate()).toBe('Name: {{ name }}');
  } finally {
    chart.cleanup();
  }
});

const datasourceState = {
  ...reduxState,
  explore: {
    ...reduxState.explore,
    form_data: { datasource: '1__table', viz_type: VizType.Table, metrics: [] },
    controls: { ...reduxState.explore.controls, row_limit: { value: 100 } },
  },
};

test('does not request datasource metadata when an unrelated control changes', () => {
  setupTableChartControlPanel();
  try {
    const fetchMetadataSpy = jest.spyOn(
      datasourceActions,
      'fetchDatasourceMetadata',
    );
    const store = createStore(datasourceState, reducerIndex);
    renderWithRouter({ initialState: datasourceState, store: store as Store });
    fetchMetadataSpy.mockClear();

    act(() => {
      store.dispatch(exploreActions.setControlValue('row_limit', 200));
    });

    expect(fetchMetadataSpy).not.toHaveBeenCalled();
  } finally {
    getChartControlPanelRegistry().remove('table');
  }
});

type Axis = 'x' | 'y';

// Explore state for a Table chart whose `<axis>_axis_title` and
// `<axis>_axis_title_margin` controls start at the given values.
const axisTitleState = (axis: Axis, title: string, margin: number) => ({
  ...reduxState,
  explore: {
    ...reduxState.explore,
    form_data: {
      datasource: '1__table',
      viz_type: VizType.Table,
      metrics: [],
    },
    controls: {
      ...reduxState.explore.controls,
      [`${axis}_axis_title`]: { value: title },
      [`${axis}_axis_title_margin`]: { value: margin },
    },
  },
});

// The arguments of a programmatic margin write made by the container itself,
// as opposed to the dispatches the tests make.
const programmaticMarginWrite = (axis: Axis) => [
  `${axis}_axis_title_margin`,
  expect.anything(),
  undefined,
  { programmatic: true },
];

const controlValue = (store: Store, name: string) =>
  (
    store.getState() as unknown as {
      explore: { controls: Record<string, { value: unknown }> };
    }
  ).explore.controls[name].value;

const marginIn = (store: Store, axis: Axis) =>
  controlValue(store, `${axis}_axis_title_margin`);

test.each<Axis>(['x', 'y'])(
  'automatic %s axis title margin adjustment ignores a transient empty value from a quick clear-and-retype',
  async axis => {
    setupTableChartControlPanel();
    try {
      const setControlValueSpy = jest.spyOn(exploreActions, 'setControlValue');

      // a custom margin above the default 30
      const initialState = axisTitleState(axis, 'Axis Label', 75);
      const store = createStore(initialState, reducerIndex);
      renderWithRouter({ initialState, store: store as Store });

      // Clear any calls from initial render
      setControlValueSpy.mockClear();

      // A transient axis title -- e.g. one cleared and then replaced, or one
      // flushed on blur mid-edit -- can briefly pass an empty value through
      // here before the retyped value settles. The margin effect must react
      // to the settled value only, not this transient one, or it would zero
      // out a custom margin and then bump it back to 30, losing the original
      // 75.
      // Commit the clear on its own so the margin effect actually sees the
      // empty value, then retype inside the debounce window.
      act(() => {
        store.dispatch(
          exploreActions.setControlValue(`${axis}_axis_title`, ''),
        );
      });
      act(() => {
        store.dispatch(
          exploreActions.setControlValue(
            `${axis}_axis_title`,
            'Axis Label Redone',
          ),
        );
      });

      // Give the debounced margin effect more than its window to settle.
      await new Promise(resolve => setTimeout(resolve, 300));

      expect(setControlValueSpy).not.toHaveBeenCalledWith(
        ...programmaticMarginWrite(axis),
      );
      expect(marginIn(store, axis)).toBe(75);
    } finally {
      getChartControlPanelRegistry().remove('table');
      jest.restoreAllMocks();
    }
  },
);

test.each<Axis>(['x', 'y'])(
  'automatic %s axis title margin adjustment yields to a margin picked inside the debounce window',
  async axis => {
    setupTableChartControlPanel();
    try {
      const setControlValueSpy = jest.spyOn(exploreActions, 'setControlValue');

      const initialState = axisTitleState(axis, '', 0);
      const store = createStore(initialState, reducerIndex);
      renderWithRouter({ initialState, store: store as Store });
      setControlValueSpy.mockClear();

      act(() => {
        store.dispatch(
          exploreActions.setControlValue(`${axis}_axis_title`, 'Axis Label'),
        );
      });
      // the user picks a margin before the adjustment timer fires
      act(() => {
        store.dispatch(
          exploreActions.setControlValue(`${axis}_axis_title_margin`, 15),
        );
      });

      await new Promise(resolve => setTimeout(resolve, 300));

      expect(setControlValueSpy).not.toHaveBeenCalledWith(
        ...programmaticMarginWrite(axis),
      );
      expect(marginIn(store, axis)).toBe(15);
    } finally {
      getChartControlPanelRegistry().remove('table');
      jest.restoreAllMocks();
    }
  },
);

test.each<Axis>(['x', 'y'])(
  'automatic %s axis title margin adjustment is dropped when the viz type changes inside the debounce window',
  async axis => {
    setupTableChartControlPanel();
    // A second viz with the same axis title and margin controls, so the
    // title carries over and the margin stays 0 across the switch. Only the
    // viz type snapshot then tells the pending adjustment it no longer
    // applies; a viz whose margin differs is already caught by the margin
    // snapshot.
    getChartControlPanelRegistry().registerValue('fake_viz', {
      controlPanelSections: [
        {
          label: 'Chart Options',
          expanded: true,
          controlSetRows: [
            [
              {
                name: `${axis}_axis_title`,
                config: { type: 'TextControl', label: 'Title', default: '' },
              },
            ],
            [
              {
                name: `${axis}_axis_title_margin`,
                config: {
                  type: 'TextControl',
                  label: 'Margin',
                  isInt: true,
                  default: 0,
                  renderTrigger: true,
                },
              },
            ],
          ],
        },
      ],
    });
    try {
      const setControlValueSpy = jest.spyOn(exploreActions, 'setControlValue');

      const initialState = axisTitleState(axis, '', 0);
      const store = createStore(initialState, reducerIndex);
      renderWithRouter({ initialState, store: store as Store });
      setControlValueSpy.mockClear();

      act(() => {
        store.dispatch(
          exploreActions.setControlValue(`${axis}_axis_title`, 'Axis Label'),
        );
      });
      // switch viz before the adjustment timer fires
      act(() => {
        store.dispatch(exploreActions.setControlValue('viz_type', 'fake_viz'));
      });
      expect(controlValue(store, `${axis}_axis_title`)).toBe('Axis Label');
      expect(marginIn(store, axis)).toBe(0);

      await new Promise(resolve => setTimeout(resolve, 300));

      // the adjustment was scheduled against the Table chart, not this one
      expect(setControlValueSpy).not.toHaveBeenCalledWith(
        ...programmaticMarginWrite(axis),
      );
      expect(marginIn(store, axis)).toBe(0);
    } finally {
      getChartControlPanelRegistry().remove('table');
      getChartControlPanelRegistry().remove('fake_viz');
      jest.restoreAllMocks();
    }
  },
);

test.each<Axis>(['x', 'y'])(
  'automatic %s axis title margin adjustment restarts its window on every title edit',
  async axis => {
    setupTableChartControlPanel();
    jest.useFakeTimers();
    try {
      const setControlValueSpy = jest.spyOn(exploreActions, 'setControlValue');

      const initialState = axisTitleState(axis, 'Axis Label', 75);
      const store = createStore(initialState, reducerIndex);
      renderWithRouter({ initialState, store: store as Store });
      setControlValueSpy.mockClear();

      const setTitle = (title: string) =>
        act(() => {
          store.dispatch(
            exploreActions.setControlValue(`${axis}_axis_title`, title),
          );
        });

      // Each edit must restart the window. If it did not, the timer from
      // the first edit would fire at 250ms, see the transient empty title
      // from the clear at 200ms, and zero the custom margin.
      setTitle('Axis Label Edited');
      act(() => jest.advanceTimersByTime(200));
      setTitle('');
      act(() => jest.advanceTimersByTime(100));
      setTitle('Axis Label Redone');
      // past the first timer's deadline and past the restarted window
      act(() => jest.advanceTimersByTime(600));

      expect(setControlValueSpy).not.toHaveBeenCalledWith(
        ...programmaticMarginWrite(axis),
      );
      expect(marginIn(store, axis)).toBe(75);
    } finally {
      jest.useRealTimers();
      getChartControlPanelRegistry().remove('table');
      jest.restoreAllMocks();
    }
  },
);

test.each<Axis>(['x', 'y'])(
  'automatic %s axis title margin adjustment is cancelled when the container unmounts inside the debounce window',
  async axis => {
    setupTableChartControlPanel();
    jest.useFakeTimers();
    try {
      const setControlValueSpy = jest.spyOn(exploreActions, 'setControlValue');

      const initialState = axisTitleState(axis, '', 0);
      const store = createStore(initialState, reducerIndex);
      const { unmount } = renderWithRouter({
        initialState,
        store: store as Store,
      });
      setControlValueSpy.mockClear();

      act(() => {
        store.dispatch(
          exploreActions.setControlValue(`${axis}_axis_title`, 'Axis Label'),
        );
      });
      // navigate away before the adjustment timer fires
      unmount();
      act(() => jest.advanceTimersByTime(600));

      expect(setControlValueSpy).not.toHaveBeenCalledWith(
        ...programmaticMarginWrite(axis),
      );
      expect(marginIn(store, axis)).toBe(0);
    } finally {
      jest.useRealTimers();
      getChartControlPanelRegistry().remove('table');
      jest.restoreAllMocks();
    }
  },
);
test('document.title falls back to the app name on unmount, not the title present at mount', async () => {
  // A direct page load of an explore URL arrives with the chart name already
  // in <title>, so restoring the title seen at mount leaves the stale name in
  // the tab after navigating away.
  const titleBeforeTest = document.title;
  document.title = 'Test Chart';
  try {
    const { unmount } = renderWithRouter({
      initialState: {
        ...reduxState,
        explore: { ...reduxState.explore, sliceName: 'Test Chart' },
      },
    });

    await waitFor(() => expect(document.title).toBe('Test Chart'));

    unmount();

    expect(document.title).toBe('Superset');
  } finally {
    document.title = titleBeforeTest;
  }
});

test('grain support requests leave the axis grain unpinned so it can be changed', async () => {
  const fetchCompatibility = jest
    .spyOn(exploreActions, 'fetchCompatibility')
    .mockImplementation(() => async () => undefined);
  const initial = stateWithControls({
    datasource: { value: '1__semantic_view' },
    x_axis: { value: 'event_time' },
    time_grain_sqla: { value: 'P1D' },
    metrics: { value: ['count'] },
  });
  renderWithRouter({
    initialState: {
      ...initial,
      explore: {
        ...initial.explore,
        datasource: {
          ...reduxState.explore.datasource,
          type: 'semantic_view',
          columns: [{ column_name: 'event_time', is_dttm: true }],
        },
      },
    },
  });
  await waitFor(() => expect(fetchCompatibility).toHaveBeenCalled());
  expect(fetchCompatibility.mock.calls.at(-1)?.slice(0, 4)).toEqual([
    'semantic_view',
    1,
    ['count'],
    ['event_time'],
  ]);
  expect(fetchCompatibility.mock.calls.at(-1)).toHaveLength(4);
});

test('viz switches refetch grain support even when selections do not change', async () => {
  const fetchCompatibility = jest
    .spyOn(exploreActions, 'fetchCompatibility')
    .mockImplementation(() => async () => undefined);
  const registry = getChartControlPanelRegistry();
  registry.registerValue('grain-switch', {
    controlPanelSections: [
      {
        controlSetRows: [
          [
            {
              name: 'x_axis',
              config: { type: 'TextControl', default: 'event_time' },
            },
          ],
          ['metrics'],
          ['time_grain_sqla'],
        ],
      },
    ],
  });
  const initial = stateWithControls({
    datasource: { value: '1__semantic_view' },
    x_axis: { value: 'event_time' },
    time_grain_sqla: { value: 'P1D' },
    metrics: { value: ['count'] },
  });
  const initialState = {
    ...initial,
    explore: {
      ...initial.explore,
      form_data: {
        datasource: '1__semantic_view',
        viz_type: VizType.Table,
        x_axis: 'event_time',
        metrics: ['count'],
        time_grain_sqla: 'P1D',
      },
      datasource: {
        ...reduxState.explore.datasource,
        type: 'semantic_view',
        columns: [{ column_name: 'event_time', is_dttm: true }],
      },
    },
  };
  const store = createStore(initialState, reducerIndex);
  try {
    renderWithRouter({ initialState, store: store as Store });
    await waitFor(() => expect(fetchCompatibility).toHaveBeenCalled());
    const previous = fetchCompatibility.mock.calls.at(-1);
    fetchCompatibility.mockClear();
    act(() => {
      store.dispatch(
        exploreActions.setControlValue('viz_type', 'grain-switch'),
      );
    });
    await waitFor(() => expect(fetchCompatibility).toHaveBeenCalled());
    expect(fetchCompatibility.mock.calls.at(-1)).toEqual(previous);
  } finally {
    registry.remove('grain-switch');
  }
});

const STOP_URL = 'glob:*/api/v1/chart/data/stop';

const loadingChartState = (controller: AbortController) => ({
  ...reduxState,
  charts: {
    1: {
      ...reduxState.charts[1],
      chartStatus: 'loading',
      chartUpdateEndTime: null,
      latestQueryId: 'running-query-id',
      queryController: controller,
    },
  },
});

const stopCalls = () => fetchMock.callHistory.calls(STOP_URL);

test('leaving Explore while the chart is loading stops its database query', async () => {
  fetchMock.post(STOP_URL, { result: { stopped: true } }, { name: STOP_URL });
  const controller = new AbortController();
  const { unmount } = renderWithRouter({
    initialState: loadingChartState(controller),
  });
  expect(await screen.findByTestId('explore-chart-panel')).toBeInTheDocument();

  unmount();

  expect(controller.signal.aborted).toBe(true);
  await waitFor(() => expect(stopCalls()).toHaveLength(1));
  const [call] = stopCalls();
  expect(JSON.parse(call.options.body as string)).toEqual({
    client_id: 'running-query-id',
  });
  expect((call.options as RequestInit).keepalive).toBe(true);
  fetchMock.removeRoute(STOP_URL);
});

test('closing or reloading the tab while the chart is loading stops its database query', async () => {
  fetchMock.post(STOP_URL, { result: { stopped: true } }, { name: STOP_URL });
  const controller = new AbortController();
  const { unmount } = renderWithRouter({
    initialState: loadingChartState(controller),
  });
  expect(await screen.findByTestId('explore-chart-panel')).toBeInTheDocument();

  act(() => {
    window.dispatchEvent(new Event('pagehide'));
  });

  expect(controller.signal.aborted).toBe(true);
  await waitFor(() => expect(stopCalls()).toHaveLength(1));
  expect((stopCalls()[0].options as RequestInit).keepalive).toBe(true);

  // The stop has already been sent; unmounting must not send it twice.
  unmount();
  await new Promise(resolve => setTimeout(resolve, 0));
  expect(stopCalls()).toHaveLength(1);
  fetchMock.removeRoute(STOP_URL);
});

test('restoring Explore from the back/forward cache re-runs a chart that pagehide stopped', async () => {
  fetchMock.post(STOP_URL, { result: { stopped: true } }, { name: STOP_URL });
  const triggerQuerySpy = jest.spyOn(chartActions, 'triggerQuery');
  renderWithRouter({
    initialState: loadingChartState(new AbortController()),
  });
  expect(await screen.findByTestId('explore-chart-panel')).toBeInTheDocument();
  triggerQuerySpy.mockClear();

  act(() => {
    window.dispatchEvent(new Event('pagehide'));
  });
  await waitFor(() => expect(stopCalls()).toHaveLength(1));

  // a pageshow that is not a bfcache restore (initial load) must not re-run
  act(() => {
    window.dispatchEvent(
      new PageTransitionEvent('pageshow', { persisted: false }),
    );
  });
  expect(triggerQuerySpy).not.toHaveBeenCalled();

  act(() => {
    window.dispatchEvent(
      new PageTransitionEvent('pageshow', { persisted: true }),
    );
  });
  expect(triggerQuerySpy).toHaveBeenCalledTimes(1);
  expect(triggerQuerySpy).toHaveBeenCalledWith(true, 1);

  // only once per stop
  act(() => {
    window.dispatchEvent(
      new PageTransitionEvent('pageshow', { persisted: true }),
    );
  });
  expect(triggerQuerySpy).toHaveBeenCalledTimes(1);
  triggerQuerySpy.mockRestore();
  fetchMock.removeRoute(STOP_URL);
});

test('restoring Explore from the back/forward cache does not re-run a chart that had finished', async () => {
  const triggerQuerySpy = jest.spyOn(chartActions, 'triggerQuery');
  renderWithRouter({
    initialState: {
      ...reduxState,
      charts: {
        1: {
          ...reduxState.charts[1],
          chartStatus: 'success',
          chartUpdateEndTime: 1700000000000,
          latestQueryId: 'finished-query-id',
        },
      },
    },
  });
  expect(await screen.findByTestId('explore-chart-panel')).toBeInTheDocument();
  triggerQuerySpy.mockClear();

  act(() => {
    window.dispatchEvent(new Event('pagehide'));
    window.dispatchEvent(
      new PageTransitionEvent('pageshow', { persisted: true }),
    );
  });

  expect(triggerQuerySpy).not.toHaveBeenCalled();
  triggerQuerySpy.mockRestore();
});

const stopThenRestore = async () => {
  act(() => {
    window.dispatchEvent(new Event('pagehide'));
  });
  await waitFor(() => expect(stopCalls()).toHaveLength(1));
  act(() => {
    window.dispatchEvent(
      new PageTransitionEvent('pageshow', { persisted: true }),
    );
  });
};

test('restoring Explore from the back/forward cache does not re-run a chart whose controls have errors', async () => {
  fetchMock.post(STOP_URL, { result: { stopped: true } }, { name: STOP_URL });
  const triggerQuerySpy = jest.spyOn(chartActions, 'triggerQuery');
  const loading = loadingChartState(new AbortController());
  renderWithRouter({
    initialState: {
      ...loading,
      explore: {
        ...loading.explore,
        controls: {
          ...loading.explore.controls,
          metric: {
            value: '',
            label: 'Metric',
            validationErrors: ['Metric is required'],
          },
        },
      },
    },
  });
  try {
    expect(
      await screen.findByTestId('explore-chart-panel'),
    ).toBeInTheDocument();
    triggerQuerySpy.mockClear();

    await stopThenRestore();

    expect(triggerQuerySpy).not.toHaveBeenCalled();
  } finally {
    triggerQuerySpy.mockRestore();
    fetchMock.removeRoute(STOP_URL);
  }
});

test('restoring Explore from the back/forward cache hands the re-run to the time range check when limits are on', async () => {
  fetchMock.post(STOP_URL, { result: { stopped: true } }, { name: STOP_URL });
  const triggerQuerySpy = jest.spyOn(chartActions, 'triggerQuery');
  // keep the held run from going out, so only the restore handler is observed
  const runOnValidSpy = jest
    .spyOn(timeRangeLimitsActions, 'setTimeRangeRunOnValid')
    .mockImplementation(() => ({ type: 'TEST_NOOP' }) as never);
  const loading = loadingChartState(new AbortController());
  renderWithRouter({
    initialState: {
      ...loading,
      explore: {
        ...loading.explore,
        timeRangeLimits: {
          status: 'loaded',
          levels: [
            {
              source: 'global',
              policy: {
                max_span: { quantity: 30, time_grain: 'P1D' },
                max_look_back: null,
                max_look_forward: null,
              },
            },
          ],
          timezone: 'UTC',
          datasetId: 1,
        },
      },
    },
  });
  try {
    expect(
      await screen.findByTestId('explore-chart-panel'),
    ).toBeInTheDocument();
    triggerQuerySpy.mockClear();
    runOnValidSpy.mockClear();

    await stopThenRestore();

    expect(triggerQuerySpy).not.toHaveBeenCalled();
    expect(runOnValidSpy).toHaveBeenCalledTimes(1);
    expect(runOnValidSpy).toHaveBeenCalledWith('mount');
  } finally {
    runOnValidSpy.mockRestore();
    triggerQuerySpy.mockRestore();
    fetchMock.removeRoute(STOP_URL);
  }
});

test('restoring Explore from the back/forward cache keeps a user run already held for the time range check', async () => {
  fetchMock.post(STOP_URL, { result: { stopped: true } }, { name: STOP_URL });
  const triggerQuerySpy = jest.spyOn(chartActions, 'triggerQuery');
  // keep the held run from going out, so only the restore handler is observed
  const runOnValidSpy = jest
    .spyOn(timeRangeLimitsActions, 'setTimeRangeRunOnValid')
    .mockImplementation(() => ({ type: 'TEST_NOOP' }) as never);
  const loading = loadingChartState(new AbortController());
  renderWithRouter({
    initialState: {
      ...loading,
      explore: {
        ...loading.explore,
        // a user run (Run button, or an AG Grid sort or column change) waiting
        // for the time range check when the page was left
        timeRangeRunOnValid: 'query',
        timeRangeLimits: {
          status: 'loaded',
          levels: [
            {
              source: 'global',
              policy: {
                max_span: { quantity: 30, time_grain: 'P1D' },
                max_look_back: null,
                max_look_forward: null,
              },
            },
          ],
          timezone: 'UTC',
          datasetId: 1,
        },
      },
    },
  });
  try {
    expect(
      await screen.findByTestId('explore-chart-panel'),
    ).toBeInTheDocument();
    triggerQuerySpy.mockClear();
    runOnValidSpy.mockClear();

    await stopThenRestore();

    // replacing it with 'mount' would drop the history entry and the other
    // steps the user's run takes when it goes out
    expect(runOnValidSpy).not.toHaveBeenCalled();
    expect(triggerQuerySpy).not.toHaveBeenCalled();
  } finally {
    runOnValidSpy.mockRestore();
    triggerQuerySpy.mockRestore();
    fetchMock.removeRoute(STOP_URL);
  }
});

test('restoring Explore from the back/forward cache leaves the re-run chart no longer stale', async () => {
  getChartControlPanelRegistry().registerValue('table', {
    controlPanelSections: [
      { label: 'Options', expanded: true, controlSetRows: [['row_limit']] },
    ],
  });
  fetchMock.post(STOP_URL, { result: { stopped: true } }, { name: STOP_URL });
  const loading = loadingChartState(new AbortController());
  const initialState = {
    ...loading,
    explore: {
      ...loading.explore,
      form_data: {
        datasource: '1__table',
        viz_type: VizType.Table,
        metrics: [],
      },
      controls: { ...loading.explore.controls, row_limit: { value: 100 } },
    },
  };
  const store = createStore(initialState, reducerIndex);
  try {
    renderWithRouter({ initialState, store: store as Store });
    expect(
      await screen.findByTestId('explore-chart-panel'),
    ).toBeInTheDocument();

    // a control changed while the chart was still loading
    act(() => {
      store.dispatch(exploreActions.setControlValue('row_limit', 200));
    });
    expect(screen.getByTestId('control-panels-container')).toHaveAttribute(
      'data-stale',
      'true',
    );

    await stopThenRestore();

    // the re-run posts the current controls, so they count as queried
    await waitFor(() =>
      expect(screen.getByTestId('control-panels-container')).toHaveAttribute(
        'data-stale',
        'false',
      ),
    );
  } finally {
    getChartControlPanelRegistry().remove('table');
    fetchMock.removeRoute(STOP_URL);
  }
});

test('leaving Explore after the chart has loaded sends no stop request', async () => {
  fetchMock.post(STOP_URL, { result: { stopped: true } }, { name: STOP_URL });
  const { unmount } = renderWithRouter({
    initialState: {
      ...reduxState,
      charts: {
        1: {
          ...reduxState.charts[1],
          chartStatus: 'success',
          chartUpdateEndTime: 1700000000000,
          latestQueryId: 'finished-query-id',
        },
      },
    },
  });
  expect(await screen.findByTestId('explore-chart-panel')).toBeInTheDocument();

  act(() => {
    window.dispatchEvent(new Event('pagehide'));
  });
  unmount();
  await new Promise(resolve => setTimeout(resolve, 0));

  expect(stopCalls()).toHaveLength(0);
  fetchMock.removeRoute(STOP_URL);
});

test('compatibility cleanup fences pending replies on unmount', async () => {
  const fetch = jest
    .spyOn(exploreActions, 'fetchCompatibility')
    .mockImplementation(() => async () => undefined);
  const reset = jest.spyOn(exploreActions, 'resetCompatibility');
  const { unmount } = renderWithRouter({ initialState: reduxState });
  await waitFor(() => expect(fetch).toHaveBeenCalled());
  reset.mockClear();
  unmount();
  expect(reset).toHaveBeenCalledTimes(1);
});

test('switching from table metrics to the pie metric preserves dimension restrictions', async () => {
  const fetchCompatibility = jest
    .spyOn(exploreActions, 'fetchCompatibility')
    .mockImplementation((_type, _id, metrics) => async dispatch => {
      dispatch(
        exploreActions.setCompatibility({
          status: 'verified',
          metrics: ['average_price', 'total_ad_spend'],
          dimensions: metrics.includes('average_price')
            ? ['region']
            : ['region', 'campaign_channel'],
        }),
      );
    });
  const registry = getChartControlPanelRegistry();
  registry.registerValue(VizType.Pie, {
    controlPanelSections: [{ controlSetRows: [['metric'], ['groupby']] }],
    formDataOverrides: (formData: QueryFormData) => ({
      ...formData,
      metric: getStandardizedControls().shiftMetric(),
      groupby: getStandardizedControls().popAllColumns(),
    }),
  });
  const initial = stateWithControls({
    datasource: { value: '1__semantic_view' },
    metrics: { value: ['average_price'] },
    groupby: { value: [] },
  });
  const initialState = {
    ...initial,
    explore: {
      ...initial.explore,
      form_data: {
        datasource: '1__semantic_view',
        viz_type: VizType.Table,
        metrics: ['average_price'],
        groupby: [],
      },
      datasource: {
        ...reduxState.explore.datasource,
        type: 'semantic_view',
        columns: [
          { column_name: 'region' },
          { column_name: 'campaign_channel' },
        ],
        metrics: [
          { id: 1, metric_name: 'average_price' },
          { id: 2, metric_name: 'total_ad_spend' },
        ],
      },
    },
  };
  const store = createStore(initialState, reducerIndex);
  const compatibleDimensions = () =>
    selectCompatibleDimensionNames(
      store.getState() as unknown as ExplorePageState,
    );
  try {
    renderWithRouter({ initialState, store: store as Store });
    await waitFor(() => expect(compatibleDimensions()).toEqual(['region']));
    fetchCompatibility.mockClear();
    act(() => {
      store.dispatch(exploreActions.setControlValue('viz_type', VizType.Pie));
    });
    await waitFor(() =>
      expect(fetchCompatibility).toHaveBeenLastCalledWith(
        'semantic_view',
        1,
        ['average_price'],
        [],
      ),
    );
    expect(compatibleDimensions()).toEqual(['region']);

    act(() => {
      store.dispatch(
        exploreActions.setControlValue('metric', 'total_ad_spend'),
      );
    });
    await waitFor(() =>
      expect(compatibleDimensions()).toContain('campaign_channel'),
    );
    expect(fetchCompatibility).toHaveBeenLastCalledWith(
      'semantic_view',
      1,
      ['total_ad_spend'],
      [],
    );
    act(() => {
      store.dispatch(exploreActions.setControlValue('metric', 'average_price'));
    });
    await waitFor(() => expect(compatibleDimensions()).toEqual(['region']));
  } finally {
    registry.remove(VizType.Pie);
  }
});

test.each([
  {
    chart: 'scatter',
    controls: {
      x: { value: 'average_price' },
      y: { value: 'total_revenue' },
    },
    metrics: ['average_price', 'total_revenue'],
    dimensions: [],
  },
  {
    chart: 'pivot',
    controls: {
      metrics: { value: ['total_revenue'] },
      groupbyRows: { value: ['region'] },
      groupbyColumns: { value: ['customer_segment'] },
    },
    metrics: ['total_revenue'],
    dimensions: ['customer_segment', 'region'],
  },
])(
  'compatibility reads the $chart member controls',
  async ({ controls, metrics, dimensions }) => {
    const fetchCompatibility = jest
      .spyOn(exploreActions, 'fetchCompatibility')
      .mockImplementation(() => async () => undefined);
    const initial = stateWithControls({
      datasource: { value: '1__semantic_view' },
      ...controls,
    });
    renderWithRouter({
      initialState: {
        ...initial,
        explore: {
          ...initial.explore,
          datasource: {
            ...reduxState.explore.datasource,
            type: 'semantic_view',
          },
        },
      },
    });
    await waitFor(() =>
      expect(fetchCompatibility).toHaveBeenLastCalledWith(
        'semantic_view',
        1,
        metrics,
        dimensions,
      ),
    );
  },
);

const versionHistoryState = (
  overrides: Partial<VersionHistoryState>,
): VersionHistoryState => ({
  isPanelOpen: false,
  entityType: null,
  include: 'all',
  preview: null,
  isPreviewApplying: false,
  sessionLog: [],
  restoreCount: 0,
  lastRestoredEntityUuid: null,
  chartNormalization: null,
  ...overrides,
});

// The flag is read on every render (the lazy panel resolves after mount), so
// it stays on for the whole test.
const withVersionHistory = async (
  versionHistory: Partial<VersionHistoryState>,
  assert: (gate: HTMLElement) => Promise<void> | void,
) => {
  const previousFlags = window.featureFlags;
  window.featureFlags = { [FeatureFlag.VersionHistory]: true };
  try {
    renderWithRouter({
      initialState: {
        ...reduxState,
        versionHistory: versionHistoryState(versionHistory),
      },
    });
    await assert(screen.getByTestId('explore-chart-version-history-gate'));
  } finally {
    window.featureFlags = previousFlags;
  }
};

test('reserves the version history panel width on the chart column while history is open', async () => {
  await withVersionHistory(
    { isPanelOpen: true, entityType: 'chart' },
    async gate => {
      expect(
        await screen.findByTestId('version-history-panel'),
      ).toBeInTheDocument();
      expect(gate).toHaveStyle({ paddingRight: '336px' });
      expect(gate.style.minWidth).toBe('');
      // Nothing in the column is covered, so nothing in it is disabled.
      expect(gate).not.toHaveAttribute('inert');
      expect(screen.getByTestId('explore-chart-panel')).toBeInTheDocument();
    },
  );
});

test('leaves the space to the chart preview while a version is previewed', async () => {
  await withVersionHistory(
    {
      isPanelOpen: true,
      entityType: 'chart',
      preview: {
        entityUuid: 'chart-uuid',
        versionUuid: 'version-uuid',
        transactionId: 1,
        headline: 'Saved chart',
        issuedAt: '2025-12-08T17:18:00',
      },
    },
    async gate => {
      expect(
        await screen.findByTestId('chart-version-preview'),
      ).toBeInTheDocument();
      // ChartVersionPreview pads itself; padding the column too would double it.
      expect(gate).not.toHaveAttribute('style');
      expect(gate).not.toHaveAttribute('inert');
    },
  );
});

test('does not reserve space on the chart column while history is closed', async () => {
  await withVersionHistory({ isPanelOpen: false }, gate => {
    expect(gate).not.toHaveAttribute('style');
    expect(gate).not.toHaveAttribute('inert');
  });
});
