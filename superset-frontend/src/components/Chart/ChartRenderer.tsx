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
import { isTreeQueryMode } from '@superset-ui/plugin-chart-ag-grid-table';
import { snakeCase, cloneDeep, isEqual } from 'lodash-es';
import {
  useCallback,
  useEffect,
  useState,
  useRef,
  useMemo,
  MouseEvent,
  ReactNode,
  memo,
} from 'react';
import {
  SuperChart,
  Behavior,
  getChartMetadataRegistry,
  getSemanticSelectionSources,
  VizType,
  isFeatureEnabled,
  FeatureFlag,
  QueryFormData,
  AnnotationData,
  DataMask,
  FilterState,
  QueryData,
  JsonObject,
  LatestQueryFormData,
  AgGridChartState,
  ContextMenuFilters,
  DataRecordFilters,
  isMatrixifyEnabled,
  type MatrixifyFormData,
  type Hooks,
} from '@superset-ui/core';
import { logging } from '@apache-superset/core/utils';
import { t } from '@apache-superset/core/translation';
import { useTheme } from '@apache-superset/core/theme';
import { Logger, LOG_ACTIONS_RENDER_CHART } from 'src/logger/LogUtils';
import { EmptyState, Tooltip } from '@superset-ui/core/components';
import { getHiddenFiltersTooltip } from 'src/dashboard/components/nativeFilters/hiddenFilterUtils';
import { ChartSource } from 'src/types/ChartSource';
import { releaseFilterKeyPublish } from 'src/dashboard/util/sharedFilterStateHold';
import type { Datasource, ChartStatus } from 'src/explore/types';
import type { Dispatch } from 'redux';
import ChartContextMenu, {
  ChartContextMenuRef,
} from './ChartContextMenu/ChartContextMenu';
import { handleChartDataResponse } from './chartAction';
import { AsyncModeOverride, resolveAsyncMode } from 'src/utils/asyncMode';
import { getTabId } from 'src/hooks/useTabId';
import { getDisplayControlNames } from 'src/explore/controlUtils/getDisplayControlNames';

// Types for filter values
type FilterValue = string | number | boolean | null | undefined;

// LegendState type based on ECharts
export interface LegendState {
  [name: string]: boolean;
}

// Caps how many distinct charts' legend state sessionStorage tracks in one
// tab session. Without this, a long-lived tab that visits many different
// charts accumulates one entry per chartId ever seen, unbounded, for as long
// as the tab stays open. Evicting the least-recently-touched chart once the
// cap is exceeded keeps total storage bounded regardless of session length.
const MAX_TRACKED_LEGEND_CHARTS = 200;
const LEGEND_LRU_KEY = 'chart_legend_lru';

function touchLegendLru(chartId: number): void {
  try {
    const raw = sessionStorage.getItem(LEGEND_LRU_KEY);
    const lru: number[] = raw ? JSON.parse(raw) : [];
    const next = [chartId, ...lru.filter(id => id !== chartId)];
    next.splice(MAX_TRACKED_LEGEND_CHARTS).forEach(evictedId => {
      sessionStorage.removeItem(`chart_legend_state_${evictedId}`);
      sessionStorage.removeItem(`chart_legend_index_${evictedId}`);
    });
    sessionStorage.setItem(LEGEND_LRU_KEY, JSON.stringify(next));
  } catch (error) {
    logging.warn(
      '[ChartRenderer] Failed to update legend LRU tracking:',
      error,
    );
  }
}

// Webpack globals declaration
declare const __webpack_require__:
  | {
      h?: () => string;
    }
  | undefined;

// Types for chart actions
interface ChartActions {
  chartRenderingSucceeded: (chartId: number) => Dispatch;
  chartRenderingFailed: (
    error: string,
    chartId: number,
    componentStack: string | null,
  ) => Dispatch;
  logEvent: (
    eventName: string,
    payload: {
      slice_id: number;
      viz_type?: string;
      start_offset: number;
      ts: number;
      duration: number;
      has_err?: boolean;
      error_details?: string;
    },
  ) => Dispatch;
  updateDataMask?: (chartId: number, dataMask: DataMask) => Dispatch;
}

// Types for own state
interface OwnState {
  searchText?: string;
  agGridFilterModel?: Record<string, unknown>;
  [key: string]: unknown;
}

// Props interface
export interface ChartRendererProps {
  annotationData?: AnnotationData;
  actions: ChartActions;
  chartId: number;
  datasource?: Datasource;
  initialValues?: DataRecordFilters;
  formData: QueryFormData;
  latestQueryFormData?: LatestQueryFormData;
  labelsColor?: Record<string, string>;
  labelsColorMap?: Record<string, string>;
  height?: number;
  width?: number;
  setControlValue?: (name: string, value: unknown) => void;
  vizType: string;
  triggerRender?: boolean;
  chartAlert?: string;
  chartStatus?: ChartStatus | null;
  queriesResponse?: QueryData[] | null;
  // The form data queriesResponse was queried with, when it is known and the
  // response can be drawn again. Without it a previous response is never
  // drawn while a new query is in flight.
  responseFormData?: QueryFormData;
  triggerQuery?: boolean;
  chartIsStale?: boolean;
  addFilter?: (
    col: string,
    vals: FilterValue[],
    merge?: boolean,
    refresh?: boolean,
  ) => void;
  onFilterMenuOpen?: (chartId: number, column: string) => void;
  onFilterMenuClose?: (chartId: number, column: string) => void;
  ownState?: OwnState;
  filterState?: FilterState;
  postTransformProps?: (props: JsonObject) => JsonObject;
  source?: ChartSource;
  emitCrossFilters?: boolean;
  /** False when the chart's cross-filter scope reaches no other chart */
  hasCrossFilterTargets?: boolean;
  cacheBusterProp?: string;
  onChartStateChange?: (chartState: AgGridChartState) => void;
  suppressLoadingSpinner?: boolean;
  asyncModeOverride?: AsyncModeOverride;
  /**
   * Set on a dashboard chart that a viewer cannot see some filters of; an
   * empty result is then explained as filtered by the dashboard owner.
   */
  hasHiddenFilters?: boolean;
}

// Async resolution is injected for self-contained chart components in
// superset-ui-core (e.g. StatefulChart), which read these off `Hooks` and cannot
// import app-level async-event middleware themselves.
type AsyncChartHooks = Pick<
  Hooks,
  'handleAsyncChartData' | 'resolveAsyncMode' | 'getTabId'
>;

// Hooks interface
interface ChartHooks extends AsyncChartHooks {
  onAddFilter: (
    col: string,
    vals: FilterValue[],
    merge?: boolean,
    refresh?: boolean,
  ) => void;
  onContextMenu?: (
    offsetX: number,
    offsetY: number,
    filters?: ContextMenuFilters,
  ) => void;
  onError: (error: Error, info: { componentStack: string } | null) => void;
  setControlValue: (name: string, value: unknown) => void;
  onFilterMenuOpen?: (chartId: number, column: string) => void;
  onFilterMenuClose?: (chartId: number, column: string) => void;
  onLegendStateChanged: (legendState: LegendState) => void;
  setDataMask: (dataMask: DataMask) => void;
  onLegendScroll: (legendIndex: number) => void;
  onChartStateChange?: (chartState: AgGridChartState) => void;
}

/**
 * Whether a chart has a previous response it can stay on screen with while a
 * new query is in flight.
 */
export function hasValidPreviousData(
  queriesResponse: QueryData[] | null | undefined,
  formData: QueryFormData,
  vizType: string,
): boolean {
  // A Matrixify grid ignores the response: each cell fetches its own data when
  // it mounts. Kept on screen, the cells would never pick up the refresh.
  if (isMatrixifyEnabled(formData as MatrixifyFormData)) {
    return false;
  }
  // A failed load leaves its errored response in the store, and the next
  // CHART_UPDATE_STARTED clears chartAlert but not queriesResponse. Checking
  // the response itself keeps that stale error from being drawn as chart data
  // while the retry is in flight.
  const hasAnyErrors = queriesResponse?.some(item => item?.error);
  // The response of a chart that fetches its own data stays empty once it has
  // loaded, so for those any response that landed counts as previous data.
  const usesEmptyState =
    !isTreeQueryMode(formData) &&
    (getChartMetadataRegistry().get(vizType)?.enableNoResults ?? true);
  const hasPreviousResponse = usesEmptyState
    ? (queriesResponse?.length ?? 0) > 0
    : Array.isArray(queriesResponse);
  return hasPreviousResponse && !hasAnyErrors;
}

// The colour settings a dashboard merges into each chart's form data. They
// change without a new query and sit in no control panel.
const DASHBOARD_COLOR_KEYS = [
  'color_scheme',
  'own_color_scheme',
  'label_colors',
  'shared_label_colors',
  'map_label_colors',
] as const;

const BLANK = {};

const BIG_NO_RESULT_MIN_WIDTH = 300;
const BIG_NO_RESULT_MIN_HEIGHT = 220;

const behaviors = [Behavior.InteractiveChart];

interface ChartRendererState {
  inContextMenu: boolean;
  legendState: LegendState | undefined;
  legendIndex: number;
}

function ChartRendererComponent({
  addFilter = () => BLANK,
  onFilterMenuOpen = () => BLANK,
  onFilterMenuClose = () => BLANK,
  initialValues = BLANK,
  setControlValue = () => {},
  ...restProps
}: ChartRendererProps): JSX.Element | null {
  const {
    annotationData,
    actions,
    chartId,
    datasource,
    formData,
    latestQueryFormData,
    height,
    width,
    vizType: propVizType,
    chartAlert,
    chartStatus,
    queriesResponse,
    responseFormData,
    chartIsStale,
    ownState,
    filterState,
    postTransformProps,
    source,
    emitCrossFilters,
    hasCrossFilterTargets = true,
    onChartStateChange,
    asyncModeOverride,
    hasHiddenFilters,
  } = restProps;

  const theme = useTheme();

  const suppressContextMenu = getChartMetadataRegistry().get(
    formData.viz_type ?? propVizType,
  )?.suppressContextMenu;

  // Derived from props/feature-flags: must NOT live in state, otherwise a
  // `source` or viz-type change on the same mounted instance would leave
  // it stale. (Pre-refactor this was a class-instance field recomputed on
  // every render — preserve that semantic by using a memo here.)
  const showContextMenu = useMemo(
    () =>
      source === ChartSource.Dashboard &&
      !suppressContextMenu &&
      isFeatureEnabled(FeatureFlag.DrillToDetail),
    [source, suppressContextMenu],
  );

  const [state, setState] = useState<ChartRendererState>(() => {
    // Restore legend state/index from sessionStorage (per-chart) so a user's
    // legend selection and scroll position survive re-renders and page changes.
    let legendState: LegendState | undefined;
    let legendIndex = 0;
    try {
      const storedState = sessionStorage.getItem(
        `chart_legend_state_${chartId}`,
      );
      if (storedState !== null) {
        legendState = JSON.parse(storedState);
      }
      const storedIndex = sessionStorage.getItem(
        `chart_legend_index_${chartId}`,
      );
      if (storedIndex !== null) {
        legendIndex = JSON.parse(storedIndex);
      }
    } catch (error) {
      logging.warn(
        '[ChartRenderer] Failed to load legend state from sessionStorage:',
        error,
      );
    }
    return {
      inContextMenu: false,
      legendState,
      legendIndex,
    };
  });

  const hasQueryResponseChangeRef = useRef(false);
  const renderStartTimeRef = useRef(0);
  const contextMenuRef = useRef<ChartContextMenuRef>(null);

  // Results are "ready" when we have a non-error queriesResponse and the
  // chartStatus reflects it. This mirrors the gating logic from the former
  // shouldComponentUpdate implementation.
  const resultsReady =
    queriesResponse &&
    ['success', 'rendered'].indexOf(chartStatus as string) > -1 &&
    !queriesResponse?.[0]?.error;

  // Track whether queriesResponse changed since the previous render so that
  // handleRenderSuccess / handleRenderFailure know whether to log render time.
  // Updating a ref during render is safe when the value doesn't affect the
  // render output (here it's read asynchronously from SuperChart callbacks).
  const prevQueriesResponseRef = useRef<QueryData[] | null | undefined>(
    queriesResponse,
  );
  if (resultsReady) {
    hasQueryResponseChangeRef.current =
      queriesResponse !== prevQueriesResponseRef.current;
  }
  useEffect(() => {
    prevQueriesResponseRef.current = queriesResponse;
  }, [queriesResponse]);

  const currentFormData =
    chartIsStale && latestQueryFormData ? latestQueryFormData : formData;
  const vizType = currentFormData.viz_type || propVizType;
  // Some charts fetch their own data and issue no top-level query (e.g. deck.gl
  // Multiple Layers, which renders its sub-layer charts), so an empty response
  // is expected and shouldn't trigger the no-results state. Honor the chart's
  // own enableNoResults metadata (defaults to true).
  const chartEnableNoResults =
    !isTreeQueryMode(currentFormData) &&
    (getChartMetadataRegistry().get(vizType)?.enableNoResults ?? true);

  // A dashboard keeps the chart on screen while its query is in flight, be it
  // an auto-refresh, a manual refresh or a filter change. The store holds the
  // previous response until the new one lands, so that response is what the
  // chart renders in the meantime.
  const isAutoRefreshing =
    Boolean(restProps.suppressLoadingSpinner) && chartStatus === 'loading';
  const isRefreshing =
    chartStatus === 'loading' &&
    (isAutoRefreshing || source === ChartSource.Dashboard);
  const hasRenderableResults =
    resultsReady ||
    (isRefreshing &&
      responseFormData !== undefined &&
      hasValidPreviousData(queriesResponse, responseFormData, vizType));

  // A filter change updates formData as soon as the new query starts, so the
  // previous response is drawn with the form data it was queried with until
  // the new one lands. What changes without a new query always comes from the
  // current form data: the dashboard's colours, and the controls a chart sets
  // on itself, such as an Area chart's stack toggle or a map's viewport.
  //
  // A plugin transforms and redraws the chart whenever it gets a new form data
  // object, and an ECharts chart replays its entrance animation when it does.
  // When the chart is already drawn with the same values, as it is when a
  // refresh starts with nothing changed, it keeps the object it has.
  const drawnFormDataRef = useRef(currentFormData);
  const renderedFormData = useMemo(() => {
    let nextFormData = currentFormData;
    if (isRefreshing && responseFormData) {
      nextFormData = { ...responseFormData };
      [...DASHBOARD_COLOR_KEYS, ...getDisplayControlNames(vizType)].forEach(
        key => {
          if (key in currentFormData) {
            nextFormData[key] = currentFormData[key];
          } else {
            delete nextFormData[key];
          }
        },
      );
    }
    return isEqual(nextFormData, drawnFormDataRef.current)
      ? drawnFormDataRef.current
      : nextFormData;
  }, [isRefreshing, responseFormData, currentFormData, vizType]);
  useEffect(() => {
    drawnFormDataRef.current = renderedFormData;
  }, [renderedFormData]);

  // Clone queriesResponse to protect against plugin mutation of Redux state.
  // Gate on `hasRenderableResults` so the deep clone doesn't run for every
  // queriesResponse identity change during loading/idle (only when results
  // are actually about to render).
  // TODO: remove once reducers use Redux Toolkit with Immer.
  const mutableQueriesResponse = useMemo(
    () => (hasRenderableResults ? cloneDeep(queriesResponse) : undefined),
    [queriesResponse, hasRenderableResults],
  );

  // Handler functions
  const handleAddFilter = useCallback(
    (col: string, vals: FilterValue[], merge = true, refresh = true): void => {
      addFilter?.(col, vals, merge, refresh);
    },
    [addFilter],
  );

  // The response the last render success was reported for. A refreshed
  // response can be reported both by the effect below and by a plugin that
  // mounts for it, and only the first report counts.
  const reportedResponseRef = useRef<QueryData[] | null | undefined>();

  const handleRenderSuccess = useCallback((): void => {
    if (reportedResponseRef.current === queriesResponse) {
      return;
    }
    reportedResponseRef.current = queriesResponse;
    if (['loading', 'rendered'].indexOf(chartStatus as string) < 0) {
      actions.chartRenderingSucceeded(chartId);
    }

    // only log chart render time which is triggered by query results change
    if (hasQueryResponseChangeRef.current) {
      actions.logEvent(LOG_ACTIONS_RENDER_CHART, {
        slice_id: chartId,
        viz_type: propVizType,
        start_offset: renderStartTimeRef.current,
        ts: new Date().getTime(),
        duration: Logger.getTimestamp() - renderStartTimeRef.current,
      });
    }
  }, [actions, chartId, chartStatus, propVizType, queriesResponse]);

  // The plugin reports render success once, after it loads. A chart kept on
  // screen through an auto-refresh stays mounted when the new response lands,
  // so that render is reported here to move the chart back to `rendered`.
  const keptOnScreenRef = useRef(false);
  useEffect(() => {
    if (chartStatus === 'loading') {
      keptOnScreenRef.current = hasRenderableResults;
      return;
    }
    const refreshLanded = keptOnScreenRef.current;
    keptOnScreenRef.current = false;
    if (refreshLanded && chartStatus === 'success') {
      handleRenderSuccess();
    }
  }, [chartStatus, handleRenderSuccess, hasRenderableResults, queriesResponse]);

  const handleRenderFailure = useCallback(
    (error: Error, info: { componentStack: string } | null): void => {
      logging.warn(error);
      actions.chartRenderingFailed(
        error.toString(),
        chartId,
        info ? info.componentStack : null,
      );

      // only trigger render log when query is changed
      if (hasQueryResponseChangeRef.current) {
        actions.logEvent(LOG_ACTIONS_RENDER_CHART, {
          slice_id: chartId,
          has_err: true,
          error_details: error.toString(),
          start_offset: renderStartTimeRef.current,
          ts: new Date().getTime(),
          duration: Logger.getTimestamp() - renderStartTimeRef.current,
        });
      }
    },
    [actions, chartId],
  );

  const handleSetControlValue = useCallback(
    (name: string, value: unknown): void => {
      if (setControlValue) {
        setControlValue(name, value);
      }
    },
    [setControlValue],
  );

  const handleOnContextMenu = useCallback(
    (offsetX: number, offsetY: number, filters?: ContextMenuFilters): void => {
      contextMenuRef.current?.open(offsetX, offsetY, filters);
      setState(prev => ({ ...prev, inContextMenu: true }));
    },
    [contextMenuRef],
  );

  const handleContextMenuSelected = useCallback((): void => {
    setState(prev => ({ ...prev, inContextMenu: false }));
  }, []);

  const handleContextMenuClosed = useCallback((): void => {
    setState(prev => ({ ...prev, inContextMenu: false }));
  }, []);

  const handleLegendStateChanged = useCallback(
    (legendState: LegendState): void => {
      setState(prev => ({ ...prev, legendState }));
      // Unsaved Explore charts all share id 0, so their legend state isn't persisted
      if (!chartId) return;
      try {
        sessionStorage.setItem(
          `chart_legend_state_${chartId}`,
          JSON.stringify(legendState),
        );
        touchLegendLru(chartId);
      } catch (error) {
        logging.warn(
          '[ChartRenderer] Failed to save legend state to sessionStorage:',
          error,
        );
      }
    },
    [chartId],
  );

  const handleLegendScroll = useCallback(
    (legendIndex: number): void => {
      setState(prev => ({ ...prev, legendIndex }));
      if (!chartId) return;
      try {
        sessionStorage.setItem(
          `chart_legend_index_${chartId}`,
          JSON.stringify(legendIndex),
        );
        touchLegendLru(chartId);
      } catch (error) {
        logging.warn(
          '[ChartRenderer] Failed to save legend index to sessionStorage:',
          error,
        );
      }
    },
    [chartId],
  );

  // When viz plugins don't handle `contextmenu` event, fallback handler
  // calls `handleOnContextMenu` with no `filters` param.
  const onContextMenuFallback = useCallback(
    (event: MouseEvent<HTMLDivElement>): void => {
      if (!state.inContextMenu) {
        event.preventDefault();
        handleOnContextMenu(event.clientX, event.clientY);
      }
    },
    [handleOnContextMenu, state.inContextMenu],
  );

  // Read through a ref so the callback, and the hooks passed to the chart,
  // keep their identity when the form data changes. A new hooks object makes
  // the plugin transform and redraw the chart, which a filter change would
  // otherwise do under the spinner as soon as its query starts.
  const dataMaskSourceRef = useRef(latestQueryFormData ?? formData);
  dataMaskSourceRef.current = latestQueryFormData ?? formData;
  const hasCrossFilterTargetsRef = useRef(hasCrossFilterTargets);
  hasCrossFilterTargetsRef.current = hasCrossFilterTargets;
  const setDataMaskCallback = useCallback(
    (incomingDataMask: DataMask) => {
      let dataMask = incomingDataMask;
      // A cross-filter from a chart whose scope reaches no other chart would
      // filter nothing, so only clearing a cross-filter or own state goes through.
      if (
        !hasCrossFilterTargetsRef.current &&
        incomingDataMask.filterState?.value !== null &&
        incomingDataMask.filterState?.value !== undefined
      ) {
        if (incomingDataMask.ownState === undefined) {
          return;
        }
        dataMask = { ownState: incomingDataMask.ownState };
      }
      if (
        dataMask.filterState !== undefined ||
        dataMask.extraFormData !== undefined
      ) {
        releaseFilterKeyPublish();
      }
      const sourceForm = dataMaskSourceRef.current;
      actions?.updateDataMask?.(
        chartId,
        sourceForm.datasource?.endsWith('__semantic_view') &&
          getSemanticSelectionSources(dataMask.extraFormData).length > 0
          ? {
              ...dataMask,
              extraFormData: {
                ...dataMask.extraFormData,
                semantic_selection_sources: [
                  ...(dataMask.extraFormData?.semantic_selection_sources ?? []),
                  ...(sourceForm.semantic_selection_sources ?? []),
                  {
                    datasource: sourceForm.datasource,
                    version: sourceForm.semantic_selection_version ?? null,
                  },
                ],
              },
            }
          : dataMask,
      );
    },
    [actions, chartId],
  );

  // Hooks object - memoized
  const hooks = useMemo<ChartHooks>(
    () => ({
      onAddFilter: handleAddFilter,
      onContextMenu: showContextMenu ? handleOnContextMenu : undefined,
      onError: handleRenderFailure,
      setControlValue: handleSetControlValue,
      onFilterMenuOpen,
      onFilterMenuClose,
      onLegendStateChanged: handleLegendStateChanged,
      setDataMask: setDataMaskCallback,
      onLegendScroll: handleLegendScroll,
      onChartStateChange,
      // Lets self-contained chart components in superset-ui-core (e.g.
      // StatefulChart) resolve async (202) chart-data responses without
      // depending on app-level async-event middleware.
      handleAsyncChartData: handleChartDataResponse,
      // Shares the async opt-in policy (feature flag + deployment default, plus
      // the per-dashboard `async_mode` override) with those self-contained
      // producers so they don't always run synchronously and honor the
      // dashboard override like the Redux chart path.
      resolveAsyncMode: () => resolveAsyncMode(asyncModeOverride),
      // Lets those producers send this tab's id on an async request so the
      // backend ref-counts the tab (per-tab cancel/detach), matching the Redux
      // chart path (see chartAction.ts).
      getTabId: () => getTabId(),
    }),
    [
      handleAddFilter,
      handleLegendScroll,
      handleLegendStateChanged,
      handleOnContextMenu,
      handleRenderFailure,
      handleSetControlValue,
      onChartStateChange,
      onFilterMenuClose,
      onFilterMenuOpen,
      setDataMaskCallback,
      showContextMenu,
      asyncModeOverride,
    ],
  );

  if (!!chartAlert || chartStatus === null) {
    return null;
  }

  if (chartStatus === 'loading' && !hasRenderableResults) {
    return null;
  }

  renderStartTimeRef.current = Logger.getTimestamp();

  // It's bad practice to use unprefixed `vizType` as classnames for chart
  // container. It may cause css conflicts as in the case of legacy table chart.
  // When migrating charts, we should gradually add a `superset-chart-` prefix
  // to each one of them.
  const snakeCaseVizType = snakeCase(vizType);
  const chartClassName =
    vizType === VizType.Table
      ? `superset-chart-${snakeCaseVizType}`
      : snakeCaseVizType;

  const webpackHash =
    process.env.WEBPACK_MODE === 'development'
      ? `-${
          // eslint-disable-next-line camelcase
          typeof __webpack_require__ !== 'undefined' &&
          // eslint-disable-next-line camelcase, no-undef
          typeof __webpack_require__.h === 'function' &&
          // eslint-disable-next-line no-undef, camelcase
          __webpack_require__.h()
        }`
      : '';

  let noResultsComponent: ReactNode;
  const noResultTitle = hasHiddenFilters
    ? t('No data matches the filters set by the dashboard owner.')
    : t('No results were returned for this query');
  const noResultDescription = hasHiddenFilters
    ? getHiddenFiltersTooltip()
    : source === ChartSource.Explore
      ? t(
          'Make sure that the controls are configured properly and the datasource contains data for the selected time range',
        )
      : undefined;
  const noResultImage = 'chart.svg';
  if (
    (width ?? 0) > BIG_NO_RESULT_MIN_WIDTH &&
    (height ?? 0) > BIG_NO_RESULT_MIN_HEIGHT
  ) {
    noResultsComponent = (
      <EmptyState
        size="large"
        title={noResultTitle}
        description={noResultDescription}
        image={noResultImage}
      />
    );
  } else {
    noResultsComponent = (
      <EmptyState title={noResultTitle} image={noResultImage} size="small" />
    );
    if (hasHiddenFilters) {
      noResultsComponent = (
        <Tooltip title={getHiddenFiltersTooltip()}>
          <div>{noResultsComponent}</div>
        </Tooltip>
      );
    }
  }

  // Check for Behavior.DRILL_TO_DETAIL to tell if chart can receive Drill to
  // Detail props or if it'll cause side-effects (e.g. excessive re-renders).
  const drillToDetailProps = getChartMetadataRegistry()
    .get(vizType)
    ?.behaviors.find(behavior => behavior === Behavior.DrillToDetail)
    ? { inContextMenu: state.inContextMenu }
    : {};
  // By pass no result component when server pagination is enabled & the table has:
  // - a backend search query, OR
  // - non-empty AG Grid filter model
  const hasSearchText = (ownState?.searchText?.length || 0) > 0;
  const hasAgGridFilters =
    ownState?.agGridFilterModel &&
    Object.keys(ownState.agGridFilterModel).length > 0;

  const renderedFormDataExtended = renderedFormData as JsonObject;
  const bypassNoResult =
    chartEnableNoResults &&
    !(
      renderedFormDataExtended?.server_pagination &&
      (hasSearchText || hasAgGridFilters)
    );

  return (
    <>
      {showContextMenu && (
        <ChartContextMenu
          ref={contextMenuRef}
          id={chartId}
          formData={renderedFormData as QueryFormData}
          setDataMask={setDataMaskCallback}
          onSelection={handleContextMenuSelected}
          onClose={handleContextMenuClosed}
        />
      )}
      <div onContextMenu={showContextMenu ? onContextMenuFallback : undefined}>
        <SuperChart
          disableErrorBoundary
          key={`${chartId}${webpackHash}`}
          id={`chart-id-${chartId}`}
          className={chartClassName}
          chartType={vizType}
          width={width}
          height={height}
          theme={theme}
          annotationData={annotationData}
          datasource={datasource}
          initialValues={initialValues}
          formData={renderedFormData}
          ownState={ownState}
          filterState={filterState}
          hooks={hooks as unknown as Parameters<typeof SuperChart>[0]['hooks']}
          behaviors={behaviors}
          queriesData={mutableQueriesResponse ?? undefined}
          onRenderSuccess={handleRenderSuccess}
          onRenderFailure={handleRenderFailure}
          noResults={noResultsComponent}
          postTransformProps={postTransformProps}
          emitCrossFilters={emitCrossFilters}
          legendState={state.legendState}
          enableNoResults={bypassNoResult}
          legendIndex={state.legendIndex}
          // Only an auto-refresh is passed on, the one refresh that shows no
          // spinner. Plugins redraw when this flips, and a chart under the
          // spinner should stay as it was drawn.
          isRefreshing={isAutoRefreshing}
          {...drillToDetailProps}
        />
      </div>
    </>
  );
}

const ChartRenderer = memo(ChartRendererComponent);

export default ChartRenderer;
