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
import { render, act, fireEvent, screen } from 'spec/helpers/testing-library';
import {
  ChartMetadata,
  getChartMetadataRegistry,
  VizType,
  JsonObject,
  FeatureFlag,
  FeatureFlagMap,
  DataMask,
  buildQueryObject,
  ErrorTypeEnum,
  Hooks,
  SupersetError,
} from '@superset-ui/core';
import ChartRenderer, {
  ChartRendererProps,
  LegendState,
  hasValidPreviousData,
} from 'src/components/Chart/ChartRenderer';
import { ChartSource } from 'src/types/ChartSource';
import {
  holdFilterKeyPublish,
  isFilterKeyPublishHeld,
  isProtectedFilterKey,
  resetFilterKeyHold,
  subscribeFilterKeyPublishRelease,
} from 'src/dashboard/util/sharedFilterStateHold';
import {
  getErrorMessageComponentRegistry,
  OAuth2RedirectMessage,
} from 'src/components/ErrorMessage';
import type { Dispatch } from 'redux';
import getFormDataWithExtraFilters from 'src/dashboard/util/charts/getFormDataWithExtraFilters';

interface MockSuperChartProps {
  postTransformProps?: (props: JsonObject) => JsonObject;
  formData?: JsonObject;
  [key: string]: unknown;
}

let mockQueryError: SupersetError | undefined;
const mockRetryQuery = jest.fn();
// Captures the props SuperChart was rendered with so the legend-state tests
// can drive the `hooks` handlers and assert on the persisted values. Must be
// `mock`-prefixed to satisfy jest's out-of-scope reference rule for factories.
let mockCapturedSuperChartProps: MockSuperChartProps | null = null;

jest.mock('@superset-ui/core', () => ({
  ...jest.requireActual('@superset-ui/core'),
  SuperChart: ({
    postTransformProps = (x: JsonObject) => x,
    isRefreshing = false,
    ...props
  }: MockSuperChartProps & { isRefreshing?: boolean }) => {
    mockCapturedSuperChartProps = props;
    return (
      <div
        data-test="mock-super-chart"
        data-is-refreshing={isRefreshing ? 'true' : 'false'}
        data-queries-data={JSON.stringify(props.queriesData ?? null)}
        data-enable-no-results={props.enableNoResults ? 'true' : 'false'}
        data-async-mode={String(
          (props.hooks as { resolveAsyncMode?: () => boolean } | undefined)?.[
            'resolveAsyncMode'
          ]?.(),
        )}
      >
        <button
          type="button"
          onClick={() =>
            (
              props.hooks as { setDataMask: (mask: DataMask) => void }
            ).setDataMask({
              extraFormData: {
                semantic_selection_sources: [
                  { datasource: 'foreign__semantic_view', version: null },
                ],
              },
            })
          }
        >
          Emit semantic mask
        </button>
        <button
          type="button"
          onClick={() =>
            (
              props.hooks as { setDataMask: (mask: DataMask) => void }
            ).setDataMask(props.formData?.testDataMask as DataMask)
          }
        >
          Emit test mask
        </button>
        {mockQueryError &&
          (props.hooks as Hooks).renderQueryError?.(
            mockQueryError,
            mockRetryQuery,
          )}
        {JSON.stringify(postTransformProps(props).formData)}
      </div>
    );
  },
}));

jest.mock(
  'src/components/Chart/ChartContextMenu/ChartContextMenu',
  () => () => <div data-test="mock-chart-context-menu" />,
);

interface MockActions {
  chartRenderingSucceeded: (chartId: number) => Dispatch;
  chartRenderingFailed: (
    error: string,
    chartId: number,
    componentStack: string | null,
  ) => Dispatch;
  logEvent: (eventName: string, payload: JsonObject) => Dispatch;
}

const mockActions: MockActions = {
  chartRenderingSucceeded: jest.fn() as unknown as (
    chartId: number,
  ) => Dispatch,
  chartRenderingFailed: jest.fn() as unknown as (
    error: string,
    chartId: number,
    componentStack: string | null,
  ) => Dispatch,
  logEvent: jest.fn() as unknown as (
    eventName: string,
    payload: JsonObject,
  ) => Dispatch,
};

const requiredProps: ChartRendererProps = {
  chartId: 1,
  datasource: {} as ChartRendererProps['datasource'],
  formData: {
    testControl: 'foo',
  } as unknown as ChartRendererProps['formData'],
  latestQueryFormData: {
    testControl: 'bar',
  } as unknown as ChartRendererProps['latestQueryFormData'],
  vizType: VizType.Table,
  source: ChartSource.Dashboard,
  actions: mockActions as ChartRendererProps['actions'],
};

declare global {
  interface Window {
    featureFlags: FeatureFlagMap;
  }
}

beforeAll(() => {
  window.featureFlags = { DRILL_TO_DETAIL: true } as FeatureFlagMap;
});
afterAll(() => {
  window.featureFlags = {} as FeatureFlagMap;
});

test('self-contained query errors offer OAuth and retry their own query on completion', async () => {
  getErrorMessageComponentRegistry().registerValue(
    ErrorTypeEnum.OAUTH2_REDIRECT,
    OAuth2RedirectMessage,
  );
  mockQueryError = {
    error_type: ErrorTypeEnum.OAUTH2_REDIRECT,
    level: 'warning',
    message: 'Authorization needed',
    extra: { url: '/connect-personal-layer', tab_id: 'personal-query-tab' },
  };
  try {
    render(<ChartRenderer {...requiredProps} />);
    expect(
      screen.getByRole('link', { name: 'provide authorization' }),
    ).toHaveAttribute('href', '/connect-personal-layer');
    act(() => {
      window.dispatchEvent(
        new StorageEvent('storage', {
          key: 'oauth2_auth_complete',
          newValue: JSON.stringify({ tabId: 'personal-query-tab' }),
        }),
      );
    });
    expect(mockRetryQuery).toHaveBeenCalledTimes(1);
  } finally {
    mockQueryError = undefined;
  }
});

test('should render SuperChart', () => {
  const { getByTestId } = render(
    <ChartRenderer {...requiredProps} chartIsStale={false} />,
  );
  expect(getByTestId('mock-super-chart')).toBeInTheDocument();
});

test('should use latestQueryFormData instead of formData when chartIsStale is true', () => {
  const { getByTestId } = render(
    <ChartRenderer {...requiredProps} chartIsStale />,
  );
  expect(getByTestId('mock-super-chart')).toHaveTextContent(
    JSON.stringify({
      testControl: 'bar',
    }),
  );
});

test('should render chart context menu', () => {
  const { getByTestId } = render(<ChartRenderer {...requiredProps} />);
  expect(getByTestId('mock-chart-context-menu')).toBeInTheDocument();
});

test('should not render chart context menu if the context menu is suppressed for given viz plugin', () => {
  getChartMetadataRegistry().registerValue(
    'chart_without_context_menu',
    new ChartMetadata({
      name: 'chart with suppressed context menu',
      thumbnail: '.png',
      suppressContextMenu: true,
    }),
  );
  const { queryByTestId } = render(
    <ChartRenderer {...requiredProps} vizType="chart_without_context_menu" />,
  );
  expect(queryByTestId('mock-chart-context-menu')).not.toBeInTheDocument();
});

test('enables the no-results state by default for a chart without enableNoResults metadata', () => {
  const { getByTestId } = render(<ChartRenderer {...requiredProps} />);
  expect(getByTestId('mock-super-chart')).toHaveAttribute(
    'data-enable-no-results',
    'true',
  );
});

test.each(['aggregate', 'raw', 'tree'])(
  'Table V2 %s selects the mode-specific empty-result policy',
  queryMode => {
    const formData = {
      datasource: '1__table',
      viz_type: VizType.TableAgGrid,
      query_mode: queryMode,
    };
    render(
      <ChartRenderer
        {...requiredProps}
        vizType={VizType.TableAgGrid}
        formData={formData}
        latestQueryFormData={formData}
        queriesResponse={[{ data: [] }, { data: [{ rowcount: 0 }] }]}
      />,
    );
    expect(screen.getByTestId('mock-super-chart')).toHaveAttribute(
      'data-enable-no-results',
      queryMode === 'tree' ? 'false' : 'true',
    );
    expect(hasValidPreviousData([], formData, VizType.TableAgGrid)).toBe(
      queryMode === 'tree',
    );
    expect(
      hasValidPreviousData([{ data: [] }], formData, VizType.TableAgGrid),
    ).toBe(true);
    expect(hasValidPreviousData(undefined, formData, VizType.TableAgGrid)).toBe(
      false,
    );
    expect(
      hasValidPreviousData(
        [{ error: 'failed' }],
        formData,
        VizType.TableAgGrid,
      ),
    ).toBe(false);
  },
);

test('honors enableNoResults: false from the chart metadata (e.g. self-fetching charts like deck.gl Multiple Layers)', () => {
  getChartMetadataRegistry().registerValue(
    'chart_without_no_results',
    new ChartMetadata({
      name: 'chart that fetches its own data',
      thumbnail: '.png',
      enableNoResults: false,
    }),
  );
  const { getByTestId } = render(
    <ChartRenderer {...requiredProps} vizType="chart_without_no_results" />,
  );
  expect(getByTestId('mock-super-chart')).toHaveAttribute(
    'data-enable-no-results',
    'false',
  );
});

test('should detect changes in matrixify properties', () => {
  const initialProps: ChartRendererProps = {
    ...requiredProps,
    formData: {
      ...requiredProps.formData,
      datasource: '',
      viz_type: VizType.Table,
      matrixify_mode_rows: 'metrics',
      matrixify_dimension_x: { dimension: 'country', values: ['USA'] },
      matrixify_dimension_y: { dimension: 'category', values: ['Tech'] },
      matrixify_charts_per_row: 3,
      matrixify_show_row_labels: true,
    },
    queriesResponse: [{ data: 'initial' } as unknown as JsonObject],
    chartStatus: 'success',
  };

  const { getByTestId } = render(<ChartRenderer {...initialProps} />);

  // Verify matrixify-related formData is forwarded through to the chart
  expect(getByTestId('mock-super-chart')).toHaveTextContent(
    JSON.stringify(initialProps.formData),
  );
});

test('should detect changes in postTransformProps', () => {
  const postTransformProps = jest.fn((x: JsonObject) => x);
  const initialProps: ChartRendererProps = {
    ...requiredProps,
    queriesResponse: [{ data: 'initial' } as unknown as JsonObject],
    chartStatus: 'success',
  };
  const { rerender } = render(<ChartRenderer {...initialProps} />);
  const updatedProps: ChartRendererProps = {
    ...initialProps,
    postTransformProps,
  };
  expect(postTransformProps).toHaveBeenCalledTimes(0);
  rerender(<ChartRenderer {...updatedProps} />);
  expect(postTransformProps).toHaveBeenCalledTimes(1);
});

test('should identify matrixify property changes correctly', () => {
  // Test that formData with different matrixify properties triggers updates
  const initialProps: ChartRendererProps = {
    ...requiredProps,
    formData: {
      datasource: '',
      viz_type: VizType.Table,
      matrixify_enable: true,
      matrixify_mode_rows: 'metrics',
      matrixify_dimension_x: { dimension: 'country', values: ['USA'] },
      matrixify_charts_per_row: 3,
    },
    queriesResponse: [{ data: 'current' } as unknown as JsonObject],
    chartStatus: 'success',
  };

  const { rerender, getByTestId } = render(<ChartRenderer {...initialProps} />);

  expect(getByTestId('mock-super-chart')).toHaveTextContent(
    JSON.stringify(initialProps.formData),
  );

  // Update with changed matrixify_dimension_x values
  const updatedProps: ChartRendererProps = {
    ...initialProps,
    formData: {
      datasource: '',
      viz_type: VizType.Table,
      matrixify_enable: true,
      matrixify_mode_rows: 'metrics',
      matrixify_dimension_x: {
        dimension: 'country',
        values: ['USA', 'Canada'], // Changed
      },
      matrixify_charts_per_row: 3,
    },
  };

  rerender(<ChartRenderer {...updatedProps} />);

  // Verify the component re-rendered with new props
  expect(getByTestId('mock-super-chart')).toHaveTextContent(
    JSON.stringify(updatedProps.formData),
  );
});

test('should handle matrixify-related form data changes', () => {
  const initialProps: ChartRendererProps = {
    ...requiredProps,
    formData: {
      datasource: '',
      viz_type: VizType.Table,
      regular_control: 'value1',
    },
    queriesResponse: [{ data: 'current' } as unknown as JsonObject],
    chartStatus: 'success',
  };

  const { rerender, getByTestId } = render(<ChartRenderer {...initialProps} />);

  expect(getByTestId('mock-super-chart')).toHaveTextContent(
    JSON.stringify(initialProps.formData),
  );

  // Enable matrixify
  const updatedProps: ChartRendererProps = {
    ...initialProps,
    formData: {
      datasource: '',
      viz_type: VizType.Table,
      matrixify_enable: true,
      matrixify_mode_rows: 'metrics', // This is a significant change
      regular_control: 'value1',
    },
  };

  rerender(<ChartRenderer {...updatedProps} />);

  // Verify the component re-rendered with matrixify enabled
  expect(getByTestId('mock-super-chart')).toHaveTextContent(
    JSON.stringify(updatedProps.formData),
  );
});

test('should detect matrixify property addition', () => {
  const initialProps: ChartRendererProps = {
    ...requiredProps,
    formData: {
      datasource: '',
      viz_type: VizType.Table,
      matrixify_enable: true,
      matrixify_mode_rows: 'metrics',
      // No matrixify_dimension_x initially
    },
    queriesResponse: [{ data: 'current' } as unknown as JsonObject],
    chartStatus: 'success',
  };

  const { rerender, getByTestId } = render(<ChartRenderer {...initialProps} />);

  expect(getByTestId('mock-super-chart')).toHaveTextContent(
    JSON.stringify(initialProps.formData),
  );

  // Add matrixify_dimension_x
  const updatedProps: ChartRendererProps = {
    ...initialProps,
    formData: {
      datasource: '',
      viz_type: VizType.Table,
      matrixify_enable: true,
      matrixify_mode_rows: 'metrics',
      matrixify_dimension_x: { dimension: 'country', values: ['USA'] }, // Added
    },
  };

  rerender(<ChartRenderer {...updatedProps} />);

  // Verify the component re-rendered with the new property
  expect(getByTestId('mock-super-chart')).toHaveTextContent(
    JSON.stringify(updatedProps.formData),
  );
});

test('should detect nested matrixify property changes', () => {
  const initialProps: ChartRendererProps = {
    ...requiredProps,
    formData: {
      datasource: '',
      viz_type: VizType.Table,
      matrixify_enable: true,
      matrixify_mode_rows: 'metrics',
      matrixify_dimension_x: {
        dimension: 'country',
        values: ['USA'],
        topN: { metric: 'sales', value: 10 },
      },
    },
    queriesResponse: [{ data: 'current' } as unknown as JsonObject],
    chartStatus: 'success',
  };

  const { rerender, getByTestId } = render(<ChartRenderer {...initialProps} />);

  expect(getByTestId('mock-super-chart')).toHaveTextContent(
    JSON.stringify(initialProps.formData),
  );

  // Change nested topN value
  const updatedProps: ChartRendererProps = {
    ...initialProps,
    formData: {
      datasource: '',
      viz_type: VizType.Table,
      matrixify_enable: true,
      matrixify_mode_rows: 'metrics',
      matrixify_dimension_x: {
        dimension: 'country',
        values: ['USA'],
        topN: { metric: 'sales', value: 15 }, // Nested change
      },
    },
  };

  rerender(<ChartRenderer {...updatedProps} />);

  // Verify the component re-rendered with the nested change
  expect(getByTestId('mock-super-chart')).toHaveTextContent(
    JSON.stringify(updatedProps.formData),
  );
});

test('renders chart during loading when suppressLoadingSpinner has valid data', () => {
  const props = {
    ...requiredProps,
    chartStatus: 'loading' as const,
    chartAlert: undefined,
    suppressLoadingSpinner: true,
    queriesResponse: [{ data: [{ value: 1 }] }],
    responseFormData: requiredProps.formData,
  };

  const { getByTestId } = render(<ChartRenderer {...props} />);
  expect(getByTestId('mock-super-chart')).toBeInTheDocument();
  expect(getByTestId('mock-super-chart')).toHaveAttribute(
    'data-is-refreshing',
    'true',
  );
  // Without the previous data SuperChart falls back to the no-results state.
  expect(getByTestId('mock-super-chart')).toHaveAttribute(
    'data-queries-data',
    JSON.stringify(props.queriesResponse),
  );
});

test('renders a dashboard chart during loading when the spinner is not suppressed', () => {
  const props = {
    ...requiredProps,
    chartStatus: 'loading' as const,
    chartAlert: undefined,
    suppressLoadingSpinner: false,
    queriesResponse: [{ data: [{ value: 1 }] }],
    responseFormData: requiredProps.formData,
  };

  const { getByTestId } = render(<ChartRenderer {...props} />);
  expect(getByTestId('mock-super-chart')).toHaveAttribute(
    'data-queries-data',
    JSON.stringify(props.queriesResponse),
  );
  // The plugin is not told about a refresh that shows the spinner: it would
  // redraw the chart it already shows.
  expect(getByTestId('mock-super-chart')).toHaveAttribute(
    'data-is-refreshing',
    'false',
  );
});

test('does not render a previous response whose form data is unknown', () => {
  // Chart withholds the form data when the response failed to render or the
  // chart mounted while its query was already in flight.
  const props = {
    ...requiredProps,
    chartStatus: 'loading' as const,
    chartAlert: undefined,
    queriesResponse: [{ data: [{ value: 1 }] }],
  };

  const { queryByTestId } = render(<ChartRenderer {...props} />);
  expect(queryByTestId('mock-super-chart')).not.toBeInTheDocument();
});

test('does not keep a Matrixify chart on screen while it refreshes', () => {
  const formData = {
    ...requiredProps.formData,
    matrixify_enable: true,
    matrixify_mode_rows: 'metrics',
    matrixify_rows: [{ label: 'count' }],
  } as unknown as ChartRendererProps['formData'];
  const props = {
    ...requiredProps,
    formData,
    chartStatus: 'loading' as const,
    chartAlert: undefined,
    queriesResponse: [{ data: [{ value: 1 }] }],
    responseFormData: formData,
  };

  const { queryByTestId } = render(<ChartRenderer {...props} />);
  expect(queryByTestId('mock-super-chart')).not.toBeInTheDocument();
});

test('does not render an Explore chart during loading', () => {
  const props = {
    ...requiredProps,
    source: ChartSource.Explore,
    chartStatus: 'loading' as const,
    chartAlert: undefined,
    queriesResponse: [{ data: [{ value: 1 }] }],
  };

  const { queryByTestId } = render(<ChartRenderer {...props} />);
  expect(queryByTestId('mock-super-chart')).not.toBeInTheDocument();
});

test('does not mark chart as refreshing when loading is not in progress', () => {
  const props = {
    ...requiredProps,
    chartStatus: 'success' as const,
    chartAlert: undefined,
    suppressLoadingSpinner: true,
    queriesResponse: [{ data: [{ value: 1 }] }],
  };

  const { getByTestId } = render(<ChartRenderer {...props} />);
  expect(getByTestId('mock-super-chart')).toHaveAttribute(
    'data-is-refreshing',
    'false',
  );
});

test('does not mark chart as refreshing when spinner suppression is disabled', () => {
  const props = {
    ...requiredProps,
    chartStatus: 'success' as const,
    chartAlert: undefined,
    suppressLoadingSpinner: false,
    queriesResponse: [{ data: [{ value: 1 }] }],
  };

  const { getByTestId } = render(<ChartRenderer {...props} />);
  expect(getByTestId('mock-super-chart')).toHaveAttribute(
    'data-is-refreshing',
    'false',
  );
});

test('threads the per-dashboard async_mode override into resolveAsyncMode for self-contained charts', () => {
  // Self-contained charts (e.g. StatefulChart / the Matrixify path) resolve
  // async mode through the injected `resolveAsyncMode` hook; it must receive the
  // dashboard override so `force_on`/`force_off` win over the deployment default,
  // matching the Redux chart path. GAQ must be on for the override to matter.
  const previousFlags = window.featureFlags;
  window.featureFlags = {
    ...previousFlags,
    [FeatureFlag.GlobalAsyncQueries]: true,
  } as FeatureFlagMap;
  try {
    const { getByTestId, rerender } = render(
      <ChartRenderer {...requiredProps} asyncModeOverride="force_off" />,
    );
    expect(getByTestId('mock-super-chart')).toHaveAttribute(
      'data-async-mode',
      'false',
    );
    rerender(<ChartRenderer {...requiredProps} asyncModeOverride="force_on" />);
    expect(getByTestId('mock-super-chart')).toHaveAttribute(
      'data-async-mode',
      'true',
    );
  } finally {
    window.featureFlags = previousFlags;
  }
});

test('does not render chart during loading when last data has errors', () => {
  // CHART_UPDATE_STARTED clears chartAlert but leaves the errored response in
  // the store, with the form data it was queried with.
  const props = {
    ...requiredProps,
    chartStatus: 'loading' as const,
    chartAlert: undefined,
    suppressLoadingSpinner: true,
    queriesResponse: [{ error: 'bad' }],
    responseFormData: requiredProps.formData,
  };

  const { queryByTestId } = render(<ChartRenderer {...props} />);
  expect(queryByTestId('mock-super-chart')).not.toBeInTheDocument();
});

// Legend state persistence (sessionStorage) — issue #31741
type LegendHooks = {
  onLegendStateChanged: (legendState: LegendState) => void;
  onLegendScroll: (legendIndex: number) => void;
};

beforeEach(() => {
  sessionStorage.clear();
  mockCapturedSuperChartProps = null;
});

test('saves legend state to sessionStorage when the legend state changes', () => {
  const mockLegendState = { series1: true, series2: false };
  const legendStateKey = `chart_legend_state_${requiredProps.chartId}`;
  expect(sessionStorage.getItem(legendStateKey)).toBeNull();

  render(<ChartRenderer {...requiredProps} />);

  expect(mockCapturedSuperChartProps).not.toBeNull();
  const hooks = mockCapturedSuperChartProps?.hooks as LegendHooks;
  expect(hooks.onLegendStateChanged).toBeDefined();

  act(() => {
    hooks.onLegendStateChanged(mockLegendState);
  });

  expect(JSON.parse(sessionStorage.getItem(legendStateKey) as string)).toEqual(
    mockLegendState,
  );
});

test('saves legend index to sessionStorage when the legend is scrolled', () => {
  const mockLegendIndex = 5;
  const legendIndexKey = `chart_legend_index_${requiredProps.chartId}`;
  expect(sessionStorage.getItem(legendIndexKey)).toBeNull();

  render(<ChartRenderer {...requiredProps} />);

  expect(mockCapturedSuperChartProps).not.toBeNull();
  const hooks = mockCapturedSuperChartProps?.hooks as LegendHooks;
  expect(hooks.onLegendScroll).toBeDefined();

  act(() => {
    hooks.onLegendScroll(mockLegendIndex);
  });

  expect(JSON.parse(sessionStorage.getItem(legendIndexKey) as string)).toBe(
    mockLegendIndex,
  );
});

test('does not persist legend state or index for unsaved charts (id 0)', () => {
  render(<ChartRenderer {...requiredProps} chartId={0} />);
  const hooks = mockCapturedSuperChartProps?.hooks as LegendHooks;

  act(() => {
    hooks.onLegendStateChanged({ series1: false });
    hooks.onLegendScroll(3);
  });

  expect(sessionStorage.getItem('chart_legend_state_0')).toBeNull();
  expect(sessionStorage.getItem('chart_legend_index_0')).toBeNull();
  expect(sessionStorage.getItem('chart_legend_lru')).toBeNull();
});

test('loads legend state from sessionStorage on mount', () => {
  const mockLegendState = { series1: true, series2: false };
  const legendStateKey = `chart_legend_state_${requiredProps.chartId}`;
  sessionStorage.setItem(legendStateKey, JSON.stringify(mockLegendState));

  render(<ChartRenderer {...requiredProps} />);

  expect(mockCapturedSuperChartProps).not.toBeNull();
  expect(mockCapturedSuperChartProps?.legendState).toEqual(mockLegendState);
});

test('loads legend index from sessionStorage on mount', () => {
  const mockLegendIndex = 10;
  const legendIndexKey = `chart_legend_index_${requiredProps.chartId}`;
  sessionStorage.setItem(legendIndexKey, JSON.stringify(mockLegendIndex));

  render(<ChartRenderer {...requiredProps} />);

  expect(mockCapturedSuperChartProps).not.toBeNull();
  expect(mockCapturedSuperChartProps?.legendIndex).toBe(mockLegendIndex);
});

test('tracks the chart in the legend LRU list when its legend state changes', () => {
  render(<ChartRenderer {...requiredProps} />);
  const hooks = mockCapturedSuperChartProps?.hooks as LegendHooks;

  act(() => {
    hooks.onLegendStateChanged({ series1: true });
  });

  expect(
    JSON.parse(sessionStorage.getItem('chart_legend_lru') as string),
  ).toEqual([requiredProps.chartId]);
});

test('evicts the least recently touched chart legend entries beyond the cap', () => {
  const evictedId = 201;
  const lru = Array.from({ length: 200 }, (_, i) => i + 2);
  sessionStorage.setItem('chart_legend_lru', JSON.stringify(lru));
  sessionStorage.setItem(`chart_legend_state_${evictedId}`, '{"a":true}');
  sessionStorage.setItem(`chart_legend_index_${evictedId}`, '3');

  render(<ChartRenderer {...requiredProps} />);
  const hooks = mockCapturedSuperChartProps?.hooks as LegendHooks;

  act(() => {
    hooks.onLegendStateChanged({ series1: true });
  });

  expect(sessionStorage.getItem(`chart_legend_state_${evictedId}`)).toBeNull();
  expect(sessionStorage.getItem(`chart_legend_index_${evictedId}`)).toBeNull();
  const next = JSON.parse(sessionStorage.getItem('chart_legend_lru') as string);
  expect(next).toHaveLength(200);
  expect(next[0]).toBe(requiredProps.chartId);
});

test('moves an already tracked chart to the front of the legend LRU list without duplicating it', () => {
  sessionStorage.setItem(
    'chart_legend_lru',
    JSON.stringify([5, 6, requiredProps.chartId, 7]),
  );

  render(<ChartRenderer {...requiredProps} />);
  const hooks = mockCapturedSuperChartProps?.hooks as LegendHooks;

  act(() => {
    hooks.onLegendScroll(2);
  });

  expect(
    JSON.parse(sessionStorage.getItem('chart_legend_lru') as string),
  ).toEqual([requiredProps.chartId, 5, 6, 7]);
});

test('chart mask updates carry the selection sources of the latest query', () => {
  // A cross-filter emitted after a filter change belongs to the query that
  // produced the rows on screen, not to the chart's first query.
  const updateDataMask = jest.fn();
  const queryFormData = (source: string) => ({
    datasource: '7__semantic_view',
    viz_type: 'table',
    semantic_selection_version: 'cube-member-id-v1',
    semantic_selection_sources: [{ datasource: source, version: null }],
  });
  const actions = {
    ...mockActions,
    updateDataMask,
  } as ChartRendererProps['actions'];
  const { rerender } = render(
    <ChartRenderer
      {...requiredProps}
      latestQueryFormData={queryFormData('first__semantic_view')}
      actions={actions}
    />,
  );
  rerender(
    <ChartRenderer
      {...requiredProps}
      latestQueryFormData={queryFormData('second__semantic_view')}
      actions={actions}
    />,
  );
  fireEvent.click(screen.getByRole('button', { name: 'Emit semantic mask' }));
  expect(updateDataMask).toHaveBeenCalledWith(
    1,
    expect.objectContaining({
      extraFormData: expect.objectContaining({
        semantic_selection_sources: [
          { datasource: 'foreign__semantic_view', version: null },
          { datasource: 'second__semantic_view', version: null },
          { datasource: '7__semantic_view', version: 'cube-member-id-v1' },
        ],
      }),
    }),
  );
});

test('chart mask updates preserve incoming and query selection provenance', () => {
  const updateDataMask = jest.fn();
  render(
    <ChartRenderer
      {...requiredProps}
      latestQueryFormData={{
        datasource: '7__semantic_view',
        viz_type: 'table',
        semantic_selection_version: 'cube-member-id-v1',
        semantic_selection_sources: [
          { datasource: 'query__semantic_view', version: null },
        ],
      }}
      actions={
        { ...mockActions, updateDataMask } as ChartRendererProps['actions']
      }
    />,
  );
  fireEvent.click(screen.getByRole('button', { name: 'Emit semantic mask' }));
  expect(updateDataMask).toHaveBeenCalledWith(
    1,
    expect.objectContaining({
      extraFormData: expect.objectContaining({
        semantic_selection_sources: [
          { datasource: 'foreign__semantic_view', version: null },
          { datasource: 'query__semantic_view', version: null },
          { datasource: '7__semantic_view', version: 'cube-member-id-v1' },
        ],
      }),
    }),
  );
});

test.each<[DataMask, boolean]>([
  [{ filterState: { value: ['East'] } }, false],
  [{ extraFormData: { filters: [] } }, false],
  [{ ownState: { page: 2 } }, true],
])('chart renderer mask %j keeps the fallback hold: %s', (mask, held) => {
  const onRelease = jest.fn();
  const unsubscribe = subscribeFilterKeyPublishRelease(onRelease);
  const updateDataMask = jest.fn(() => {
    expect(isFilterKeyPublishHeld()).toBe(held);
    return jest.fn() as Dispatch;
  });
  holdFilterKeyPublish('original-key');
  try {
    render(
      <ChartRenderer
        {...requiredProps}
        formData={{ ...requiredProps.formData, testDataMask: mask }}
        actions={{ ...requiredProps.actions, updateDataMask }}
      />,
    );
    fireEvent.click(screen.getByRole('button', { name: 'Emit test mask' }));
    expect(updateDataMask).toHaveBeenCalledWith(requiredProps.chartId, mask);
    expect(isFilterKeyPublishHeld()).toBe(held);
    expect(onRelease).toHaveBeenCalledTimes(held ? 0 : 1);
    expect(isProtectedFilterKey('original-key')).toBe(true);
  } finally {
    unsubscribe();
    resetFilterKeyHold();
  }
});

test.each(
  (
    [
      { ownState: { currentPage: 0, pageSize: 10 } },
      { extraFormData: { filters: [] }, filterState: { value: null } },
      { extraFormData: { time_range: 'No filter' } },
    ] as DataMask[]
  ).flatMap(mask => [
    { mask, sourceId: 7, targetId: 8 },
    { mask, sourceId: 8, targetId: 7 },
  ]),
)(
  'semantic non-member mask does not contaminate another dashboard view: %j',
  ({ mask, sourceId, targetId }) => {
    const updateDataMask = jest.fn();
    const source = {
      ...requiredProps.formData,
      datasource: `${sourceId}__semantic_view`,
      semantic_selection_version: 'source-v1',
      testDataMask: mask,
    };
    render(
      <ChartRenderer
        {...requiredProps}
        formData={source}
        latestQueryFormData={source}
        actions={{ ...requiredProps.actions, updateDataMask }}
      />,
    );
    fireEvent.click(screen.getByRole('button', { name: 'Emit test mask' }));
    const emitted: DataMask = updateDataMask.mock.calls[0][1];
    const target = {
      datasource: `${targetId}__semantic_view`,
      viz_type: 'table',
      semantic_selection_version: 'target-v1',
    };
    const merged = getFormDataWithExtraFilters({
      chart: { id: 2, form_data: target },
      chartConfiguration: {},
      filters: {},
      sliceId: 2,
      nativeFilters: {},
      dataMask: { 1: { id: '1', ...emitted } },
      extraControls: {},
      allSliceIds: [1, 2],
    });
    expect(merged.extra_filters).toEqual([]);
    expect(
      buildQueryObject({
        ...merged,
        datasource: target.datasource,
        viz_type: target.viz_type,
        extra_filters: [],
      }).extras?.semantic_selection_version,
    ).toBe('target-v1');
    expect(
      buildQueryObject({
        ...merged,
        datasource: target.datasource,
        viz_type: target.viz_type,
        extra_filters: [],
        result_format: 'csv',
      }).extras?.semantic_selection_version,
    ).toBe('target-v1');
    expect(updateDataMask).toHaveBeenCalledWith(requiredProps.chartId, mask);
  },
);

test('semantic member filters still carry the source view identity', () => {
  const updateDataMask = jest.fn();
  const mask: DataMask = {
    extraFormData: { filters: [{ col: 'status', op: 'IN', val: ['open'] }] },
  };
  const source = {
    ...requiredProps.formData,
    datasource: '7__semantic_view',
    semantic_selection_version: 'source-v1',
    testDataMask: mask,
  };
  render(
    <ChartRenderer
      {...requiredProps}
      formData={source}
      latestQueryFormData={source}
      actions={{ ...requiredProps.actions, updateDataMask }}
    />,
  );
  fireEvent.click(screen.getByRole('button', { name: 'Emit test mask' }));
  expect(updateDataMask).toHaveBeenCalledWith(requiredProps.chartId, {
    extraFormData: {
      ...mask.extraFormData,
      semantic_selection_sources: [
        { datasource: '7__semantic_view', version: 'source-v1' },
      ],
    },
  });
});

const appliedCrossFilter: DataMask = {
  extraFormData: { filters: [{ col: 'gender', op: 'IN', val: ['boy'] }] },
  filterState: { value: ['boy'] },
};

test.each<[string, DataMask, DataMask | undefined]>([
  ['drops an applied cross-filter', appliedCrossFilter, undefined],
  [
    'keeps the own state of a mask that also applies a cross-filter',
    { ...appliedCrossFilter, ownState: { page: 2 } },
    { ownState: { page: 2 } },
  ],
  [
    'passes a cleared cross-filter through',
    { extraFormData: { filters: [] }, filterState: { value: null } },
    { extraFormData: { filters: [] }, filterState: { value: null } },
  ],
  [
    'passes an own-state-only mask through',
    { ownState: { page: 2 } },
    { ownState: { page: 2 } },
  ],
])(
  'a chart whose cross-filter scope has no targets %s',
  (_name, mask, expected) => {
    const updateDataMask = jest.fn();
    render(
      <ChartRenderer
        {...requiredProps}
        hasCrossFilterTargets={false}
        formData={{ ...requiredProps.formData, testDataMask: mask }}
        actions={{ ...requiredProps.actions, updateDataMask }}
      />,
    );
    fireEvent.click(screen.getByRole('button', { name: 'Emit test mask' }));
    if (expected) {
      expect(updateDataMask).toHaveBeenCalledWith(
        requiredProps.chartId,
        expected,
      );
    } else {
      expect(updateDataMask).not.toHaveBeenCalled();
    }
  },
);

test('a chart whose cross-filter scope has targets applies cross-filters', () => {
  const updateDataMask = jest.fn();
  render(
    <ChartRenderer
      {...requiredProps}
      hasCrossFilterTargets
      formData={{ ...requiredProps.formData, testDataMask: appliedCrossFilter }}
      actions={{ ...requiredProps.actions, updateDataMask }}
    />,
  );
  fireEvent.click(screen.getByRole('button', { name: 'Emit test mask' }));
  expect(updateDataMask).toHaveBeenCalledWith(
    requiredProps.chartId,
    appliedCrossFilter,
  );
});

test('a SQL chart click mask is excluded from a versioned semantic receiver', () => {
  const mask: DataMask = {
    extraFormData: {
      filters: [{ col: 'Orders.country', op: 'IN', val: ['US'] }],
    },
    filterState: { value: ['US'] },
  };
  const source = {
    ...requiredProps.formData,
    datasource: '12__table',
    testDataMask: mask,
  };
  const updateDataMask = jest.fn();
  render(
    <ChartRenderer
      {...requiredProps}
      formData={source}
      latestQueryFormData={source}
      actions={{ ...requiredProps.actions, updateDataMask }}
    />,
  );
  fireEvent.click(screen.getByRole('button', { name: 'Emit test mask' }));
  const emitted: DataMask = updateDataMask.mock.calls[0][1];
  expect(emitted).toEqual(mask);
  const merged = getFormDataWithExtraFilters({
    chart: {
      id: 2,
      form_data: {
        datasource: '3__semantic_view',
        viz_type: 'table',
        semantic_selection_version: 'cube-member-id-v1',
      },
    },
    chartConfiguration: {
      1: { id: 1, crossFilters: { scope: 'global', chartsInScope: [2] } },
    },
    sourceDatasources: { 1: source.datasource },
    filters: {},
    sliceId: 2,
    nativeFilters: {},
    dataMask: { 1: { id: '1', ...emitted } },
    extraControls: {},
    allSliceIds: [1, 2],
  });
  expect(merged.extra_form_data?.filters ?? []).toEqual([]);
  expect(
    buildQueryObject({
      extra_form_data: merged.extra_form_data,
      semantic_selection_version: merged.semantic_selection_version,
      datasource: '3__semantic_view',
      viz_type: 'table',
    }).extras?.semantic_selection_version,
  ).toBe('cube-member-id-v1');
});
