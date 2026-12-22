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
/* eslint camelcase: 0 */
import {
  ComponentType,
  Suspense,
  memo,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { lazyWithRetry } from 'src/utils/lazyWithRetry';
import { bindActionCreators, Dispatch } from 'redux';
import { connect, useSelector } from 'react-redux';
import { shallowEqual } from 'src/utils/shallowEqual';
import {
  useChangeEffect,
  useComponentDidMount,
  usePrevious,
  isMatrixifyEnabled,
  isFeatureEnabled,
  FeatureFlag,
  QueryFormData,
  JsonObject,
  MatrixifyFormData,
  DatasourceType,
  ensureIsArray,
} from '@superset-ui/core';
import {
  ControlStateMapping,
  ControlPanelState,
} from '@superset-ui/chart-controls';
import { ChartLegendNamesContext } from '@superset-ui/plugin-chart-echarts';
import { styled, css, useTheme } from '@apache-superset/core/theme';
import { t } from '@apache-superset/core/translation';
import { logging } from '@apache-superset/core/utils';
import { debounce, isEqual, isObjectLike, omit, pick } from 'lodash-es';
import { Resizable } from 're-resizable';
import { useHistory } from 'react-router-dom';
import type { Action, Location } from 'history';
import { ActionButton, Constants, Tooltip } from '@superset-ui/core/components';
import { usePluginContext } from 'src/components';
import { Global } from '@emotion/react';
import { Icons } from '@superset-ui/core/components/Icons';
import {
  getItem,
  setItem,
  LocalStorageKeys,
} from 'src/utils/localStorageHelpers';
import { RESERVED_CHART_URL_PARAMS, URL_PARAMS } from 'src/constants';
import {
  QUERY_MODE_REQUISITES,
  ExploreStandaloneMode,
} from 'src/explore/constants';
import { areObjectsEqual } from 'src/reduxUtils';
import * as logActions from 'src/logger/actions';
import {
  LOG_ACTIONS_MOUNT_EXPLORER,
  LOG_ACTIONS_CHANGE_EXPLORE_CONTROLS,
} from 'src/logger/LogUtils';
import { getUrlParam } from 'src/utils/urlUtils';
import { sanitizeDocumentTitle } from 'src/utils/sanitizeDocumentTitle';
import cx from 'classnames';
import * as chartActions from 'src/components/Chart/chartAction';
import { fetchDatasourceMetadata } from 'src/dashboard/actions/datasources';
import { mergeExtraFormData } from 'src/dashboard/components/nativeFilters/utils';
import { postFormData, putFormData } from 'src/explore/exploreUtils/formData';
import { datasourcesActions } from 'src/explore/actions/datasourcesActions';
import { mountExploreUrl, stopChartQuery } from 'src/explore/exploreUtils';
import {
  getChartStateFromHistoryState,
  isSameChartState,
  selectRestoreTarget,
  toChartStateHistoryState,
} from 'src/explore/exploreUtils/exploreHistory';
import { getFormDataFromControls } from 'src/explore/controlUtils';
import * as exploreActions from 'src/explore/actions/exploreActions';
import * as saveModalActions from 'src/explore/actions/saveModalActions';
import {
  ExploreTimeRangeCheck,
  ExploreTimeRangeLimits,
  timeRangeLimitsActions,
  TimeRangeRunOnValid,
} from 'src/explore/actions/timeRangeLimitsActions';
import { useTabId } from 'src/hooks/useTabId';
import withToasts from 'src/components/MessageToasts/withToasts';
import {
  ChartState,
  Datasource,
  ExplorePageInitialData,
  ExplorePageState,
  SaveActionType,
} from 'src/explore/types';
import { Slice } from 'src/types/Chart';
import { User } from 'src/types/bootstrapTypes';
import {
  selectIsChartVersionPreviewActive,
  selectIsVersionHistoryPanelOpen,
} from 'src/features/versionHistory/reducer';
import { VERSION_HISTORY_PANEL_WIDTH } from 'src/features/versionHistory/constants';
import ExploreChartPanel from '../ExploreChartPanel';
import ConnectedControlPanelsContainer from '../ControlPanelsContainer';
import SaveModal from '../SaveModal';
import DataSourcePanel from '../DatasourcePanel';
import ConnectedExploreChartHeader from '../ExploreChartHeader';
import ExploreContainer from '../ExploreContainer';
import ViewListExtension from 'src/components/ViewListExtension';
import { ViewLocations } from 'src/core/viewLocations';
import {
  ExploreTimeRangeLimitsProvider,
  useExploreLimitsRun,
  useExploreRunOnValid,
  useExploreTimeRangeStatus,
  useExploreUserRuns,
} from './useExploreTimeRangeLimits';

// Lazy-loaded so deployments with the VersionHistory flag off never pay
// the bundle cost of the feature's component graph.
const ExploreVersionHistory = lazyWithRetry(
  () => import('src/features/versionHistory/ExploreVersionHistory'),
);
const ChartVersionPreview = lazyWithRetry(
  () => import('src/features/versionHistory/ChartVersionPreview'),
);

const ExplorePanelContainer = styled.div`
  ${({ theme }) => css`
    text-align: left;
    position: relative;
    width: 100%;
    max-height: 100%;
    background-color: ${theme.colorBgContainer};
    min-height: 0;
    display: flex;
    flex: 1;
    flex-wrap: nowrap;
    border-top: 1px solid ${theme.colorSplit};
    .explore-column {
      display: flex;
      flex-direction: column;
      padding: ${theme.sizeUnit * 2}px 0;
      max-height: 100%;
    }
    .data-source-selection {
      padding: ${theme.sizeUnit * 2}px 0;
      border-right: 1px solid ${theme.colorSplit};
    }
    .main-explore-content {
      flex: 1;
      min-width: ${theme.sizeUnit * 128}px;
      border-left: 1px solid ${theme.colorSplit};
      padding: 0 ${theme.sizeUnit * 4}px;
      .panel {
        margin-bottom: 0;
      }
    }
    .controls-column {
      align-self: flex-start;
      padding: 0;
    }
    .title-container {
      position: relative;
      display: flex;
      flex-direction: row;
      padding: 0 ${theme.sizeUnit * 2}px 0 ${theme.sizeUnit * 4}px;
      justify-content: space-between;
      .horizontal-text {
        font-size: ${theme.fontSize}px;
        font-weight: ${theme.fontWeightStrong};
        line-height: 1.5;
        display: inline-block;
        height: auto;
        overflow: visible;
      }
    }
    .no-show {
      display: none;
    }
    .vertical-text {
      writing-mode: vertical-rl;
      text-orientation: mixed;
    }
    .sidebar {
      height: 100%;
      padding: ${theme.sizeUnit * 2}px;
      width: ${theme.sizeUnit * 8}px;
    }
    .collapse-icon > svg {
      color: ${theme.colorPrimary};
    }
  `};
`;

const updateHistory = debounce(
  async (
    formData,
    datasourceId,
    datasourceType,
    isReplace,
    standalone,
    force,
    title,
    tabId,
    history,
    sliceId,
  ) => {
    const payload = { ...formData };
    const chartId = formData.slice_id;
    const params = new URLSearchParams(history.location.search);
    const additionalParam = Object.fromEntries(params);

    if (chartId) {
      additionalParam[URL_PARAMS.sliceId.name] = chartId;
    } else {
      additionalParam[URL_PARAMS.datasourceId.name] = datasourceId;
      additionalParam[URL_PARAMS.datasourceType.name] = datasourceType;
    }

    const urlParams = payload?.url_params || {};
    Object.entries(urlParams).forEach(([key, value]) => {
      if (!RESERVED_CHART_URL_PARAMS.includes(key)) {
        additionalParam[key] = value as string;
      }
    });

    try {
      let key: string | null | undefined;
      if (isReplace) {
        key = await postFormData(
          datasourceId,
          datasourceType,
          formData,
          chartId,
          tabId,
        );
      } else {
        key = getUrlParam(URL_PARAMS.formDataKey);
        if (key) {
          await putFormData(
            datasourceId,
            datasourceType,
            key,
            formData,
            chartId,
            tabId,
          );
        }
      }
      // avoid race condition in case user changes route before explore updates the url
      if (history.location.pathname.startsWith('/explore')) {
        const url = mountExploreUrl(
          standalone ? URL_PARAMS.standalone.name : 'base',
          {
            [URL_PARAMS.formDataKey.name]: key ?? '',
            // Carry the active mode through, so mode 2 is not rewritten to 1.
            ...(standalone ? { [URL_PARAMS.standalone.name]: standalone } : {}),
            ...additionalParam,
          },
          force,
          false,
        );
        const previousChartState = getChartStateFromHistoryState(
          history.location.state,
        );
        const state = toChartStateHistoryState(payload, sliceId);
        if (
          isReplace ||
          !previousChartState ||
          isEqual(previousChartState, getChartStateFromHistoryState(state))
        ) {
          history.replace(url, state);
        } else {
          // one entry per chart state is what makes the Back button undo it
          history.push(url, state);
        }
      }
    } catch (e) {
      logging.warn('Failed at altering browser history', e);
    }
  },
  1000,
);

type DefaultSidebarWidthKey = 'controls_width' | 'datasource_width';

const defaultSidebarsWidth: Record<DefaultSidebarWidthKey, number> = {
  controls_width: 320,
  datasource_width: 300,
};

function getSidebarWidths(
  key: LocalStorageKeys.ControlsWidth | LocalStorageKeys.DatasourceWidth,
): number {
  const defaultKey =
    key === LocalStorageKeys.ControlsWidth
      ? 'controls_width'
      : 'datasource_width';
  return getItem(key, defaultSidebarsWidth[defaultKey]);
}

function setSidebarWidths(
  key: LocalStorageKeys.ControlsWidth | LocalStorageKeys.DatasourceWidth,
  dimension: { width: number },
) {
  const newDimension = Number(getSidebarWidths(key)) + dimension.width;
  setItem(key, newDimension);
}

// Chart types that use aggregation and can have multiple values in tooltips
const AGGREGATED_CHART_TYPES = [
  // Deck.gl aggregated charts
  'deck_screengrid',
  'deck_heatmap',
  'deck_contour',
  'deck_hex',
  'deck_grid',
  // Other aggregated chart types can be added here
  'heatmap',
  'treemap',
  'sunburst',
  'pie',
  'donut',
  'histogram',
  'table',
];

function isAggregatedChartType(vizType: string | undefined): boolean {
  return vizType ? AGGREGATED_CHART_TYPES.includes(vizType) : false;
}

interface ExploreRootState {
  explore: {
    controls: ControlStateMapping;
    slice: Slice | null;
    datasource: Datasource;
    metadata?: ExplorePageInitialData['metadata'];
    hiddenFormData?: Partial<QueryFormData>;
    isDatasourceMetaLoading: boolean;
    isStarred: boolean;
    can_add: boolean;
    can_download: boolean;
    can_overwrite: boolean;
    sliceName?: string;
    triggerRender: boolean;
    // Seeded by hydrateExplore from getUrlParam(URL_PARAMS.standalone), so this is
    // the coerced numeric mode, or null when the param is absent or unparseable.
    standalone: number | null;
    force: boolean;
    form_data?: QueryFormData;
    saveAction?: SaveActionType | null;
    timeRangeLimits?: ExploreTimeRangeLimits;
    timeRangeCheck?: ExploreTimeRangeCheck;
    timeRangeRunOnValid?: TimeRangeRunOnValid | null;
  };
  charts: Record<number, ChartState>;
  common: {
    conf: {
      SUPERSET_WEBSERVER_TIMEOUT: number;
    };
  };
  impressionId: string;
  dataMask: Record<number, { ownState?: JsonObject }>;
  reports: JsonObject;
  user: User;
  saveModal: {
    isVisible: boolean;
  };
}

interface OwnProps {
  addDangerToast: (msg: string) => void;
  addSuccessToast?: (msg: string) => void;
}

interface StateProps {
  isDatasourceMetaLoading: boolean;
  datasource: Datasource;
  datasource_type: DatasourceType;
  datasourceId: number;
  dashboardId?: number;
  colorScheme?: string;
  ownColorScheme?: string;
  dashboardColorScheme?: string;
  controls: ControlStateMapping;
  can_add: boolean;
  can_download: boolean;
  can_overwrite: boolean;
  column_formats: JsonObject | null;
  containerId: string;
  isStarred: boolean;
  slice: Slice | null;
  sliceName: string | null;
  triggerRender: boolean;
  form_data: QueryFormData;
  table_name?: string;
  vizType?: string;
  standalone: number;
  force: boolean;
  chart: ChartState;
  timeout: number;
  ownState?: JsonObject;
  impressionId: string;
  user: User;
  exploreState: ExplorePageState['explore'];
  reports: JsonObject;
  metadata?: ExplorePageInitialData['metadata'];
  saveAction?: SaveActionType | null;
  isSaveModalVisible: boolean;
  timeRangeLimits?: ExploreTimeRangeLimits;
  timeRangeCheck?: ExploreTimeRangeCheck;
  timeRangeRunOnValid?: TimeRangeRunOnValid | null;
}

// Combined actions from all action modules used in Explore
// Note: These modules export both action creators AND action type constants,
// Using a callable signature to allow TypeScript to understand these are functions
interface DispatchProps {
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  actions: Record<string, (...args: any[]) => any>;
}

export type ExploreViewContainerProps = StateProps & DispatchProps & OwnProps;

function ExploreViewContainer(props: ExploreViewContainerProps) {
  const dynamicPluginContext = usePluginContext();
  const dynamicPlugin = props.vizType
    ? dynamicPluginContext.dynamicPlugins[props.vizType]
    : undefined;
  const isDynamicPluginLoading = dynamicPlugin && dynamicPlugin.mounting;
  const wasDynamicPluginLoading = usePrevious(isDynamicPluginLoading);

  /** the state of controls in the previous render */
  const previousControls = usePrevious(props.controls);
  /** the state of controls last time a query was triggered */
  const [lastQueriedControls, setLastQueriedControls] = useState(
    props.controls,
  );
  /** set while the chart state of a popped history entry is being applied */
  const restoringFromHistory = useRef(false);
  const restoreTarget = useSelector(selectRestoreTarget, shallowEqual);
  /**
   * A transient axis title -- e.g. one cleared and then replaced, or one
   * flushed on blur mid-edit -- can reach here. These debounce the
   * resulting margin adjustment so a fleeting empty/non-empty value
   * doesn't clobber a margin the user already customized.
   */
  const xAxisTitleMarginTimeoutRef = useRef<ReturnType<
    typeof setTimeout
  > | null>(null);
  const yAxisTitleMarginTimeoutRef = useRef<ReturnType<
    typeof setTimeout
  > | null>(null);
  // The margin timers read controls through this ref so they see the latest
  // values (e.g. a margin picked during the debounce window), not the render
  // that scheduled them.
  const latestControlsRef = useRef(props.controls);
  latestControlsRef.current = props.controls;

  const [isCollapsed, setIsCollapsed] = useState(false);
  const [width, setWidth] = useState(
    getSidebarWidths(LocalStorageKeys.DatasourceWidth),
  );
  const tabId = useTabId();
  const history = useHistory();
  const isChartVersionPreviewActive = useSelector(
    selectIsChartVersionPreviewActive,
  );
  const isVersionHistoryPanelOpen = useSelector(
    selectIsVersionHistoryPanelOpen,
  );
  // ChartVersionPreview reserves the panel's width itself while previewing.
  const reservesVersionHistorySpace =
    isFeatureEnabled(FeatureFlag.VersionHistory) &&
    isVersionHistoryPanelOpen &&
    !isChartVersionPreviewActive;

  const { chartStatus, latestQueryFormData, queriesResponse } = props.chart;
  const { viz_type: vizType } = props.form_data;
  const [renderedLegend, setRenderedLegend] = useState<{
    response: ChartState['queriesResponse'];
    vizType: string;
    names: string[] | undefined;
  }>();
  const reportLegendNames = useCallback(
    (names: string[] | undefined) => {
      setRenderedLegend(previous =>
        previous &&
        previous.response === queriesResponse &&
        previous.vizType === vizType &&
        isEqual(previous.names, names)
          ? previous
          : { response: queriesResponse, vizType, names },
      );
    },
    [queriesResponse, vizType],
  );
  const canUseLegendNames =
    props.controls.highlight_deselected_series &&
    !!queriesResponse?.length &&
    latestQueryFormData?.viz_type === vizType &&
    (chartStatus === 'success' || chartStatus === 'rendered') &&
    !isMatrixifyEnabled(props.form_data as MatrixifyFormData);
  // A new response can reach Explore before its preview has rendered.
  const legendNames =
    canUseLegendNames &&
    renderedLegend &&
    renderedLegend.response === queriesResponse &&
    renderedLegend.vizType === vizType
      ? renderedLegend.names
      : undefined;

  const theme = useTheme();

  // Update document title when slice name changes
  useEffect(() => {
    if (props.sliceName) {
      document.title = sanitizeDocumentTitle(props.sliceName);
    }
  }, [props.sliceName]);

  // Restore the app title on unmount. The title at mount is not a usable
  // fallback: a direct page load already has the server-rendered name in it.
  useEffect(
    () => () => {
      document.title = theme?.brandAppName || theme?.brandLogoAlt || 'Superset';
    },
    [theme?.brandAppName, theme?.brandLogoAlt],
  );

  // M3 + M4: fire compatibility check on mount and whenever the metric /
  // dimension selection changes.  Only semantic views use the endpoint;
  // SQL datasets short-circuit to null inside fetchCompatibility.
  const selectedMetrics = useMemo(
    () =>
      ensureIsArray(props.form_data.metrics).filter(
        (m): m is string => typeof m === 'string',
      ),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [JSON.stringify(props.form_data.metrics)],
  );
  const selectedDimensions = useMemo(
    () =>
      [
        ...ensureIsArray(props.form_data.groupby),
        ...ensureIsArray(props.form_data.columns),
        ...(props.form_data.x_axis ? [props.form_data.x_axis] : []),
        ...(props.form_data.is_timeseries &&
        typeof props.form_data.granularity_sqla === 'string'
          ? [props.form_data.granularity_sqla]
          : []),
      ]
        .map(d =>
          typeof d === 'string'
            ? d
            : d?.isColumnReference
              ? d.sqlExpression
              : undefined,
        )
        .filter((d): d is string => typeof d === 'string'),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [
      JSON.stringify(props.form_data.groupby),
      JSON.stringify(props.form_data.columns),
      props.form_data.x_axis,
      props.form_data.is_timeseries,
      props.form_data.granularity_sqla,
    ],
  );
  useEffect(() => {
    props.actions.fetchCompatibility(
      props.datasource.type,
      props.datasource.id as number,
      selectedMetrics,
      selectedDimensions,
    );
    return () => {
      props.actions.resetCompatibility();
    };
    // A viz switch resets compatibility even when member selections stay the same.
  }, [
    props.datasource.id,
    props.datasource.type,
    props.form_data.viz_type,
    selectedMetrics,
    selectedDimensions,
  ]);
  const limitsRun = useExploreLimitsRun(props);
  const { limitsOn, queryFormData, isQueryAllowed } = limitsRun;

  const addHistory = useCallback(
    async ({
      isReplace = false,
      title,
    }: { isReplace?: boolean; title?: string } = {}) => {
      const formData = props.dashboardId
        ? {
            ...props.form_data,
            dashboardId: props.dashboardId,
          }
        : props.form_data;
      const { id: datasourceId, type: datasourceType } = props.datasource;

      updateHistory(
        formData,
        datasourceId,
        datasourceType,
        isReplace,
        props.standalone,
        props.force,
        title,
        tabId,
        history,
        restoreTarget.slice_id,
      );
    },
    [
      props.dashboardId,
      props.form_data,
      props.datasource.id,
      props.datasource.type,
      restoreTarget.slice_id,
      props.standalone,
      props.force,
      tabId,
      history,
    ],
  );

  const hasControlErrors = useMemo(
    () =>
      Object.values(props.controls).some(
        control =>
          control.validationErrors && control.validationErrors.length > 0,
      ),
    [props.controls],
  );
  const isChartLoading = props.chart.chartStatus === 'loading';

  const onQuery = useCallback(() => {
    if (isChartVersionPreviewActive) {
      return;
    }
    if (limitsRun.holdRun()) {
      return;
    }
    props.actions.setForceQuery(false);

    // Skip main query if Matrixify is enabled
    if (isMatrixifyEnabled(props.form_data as MatrixifyFormData)) {
      if (
        (props.form_data as { use_secondary_dataset?: unknown })
          .use_secondary_dataset
      ) {
        const message = t(
          'Matrixify is not available for charts that use two datasets. Turn off Matrixify or the second dataset.',
        );
        props.actions.chartUpdateFailed(
          [
            {
              error: message,
              errors: [
                {
                  error_type: 'GENERIC_COMMAND_ERROR',
                  message,
                  level: 'error',
                  extra: {},
                },
              ],
            },
          ],
          props.chart.id,
        );
        return;
      }
      // Set chart to success state since Matrixify will handle its own queries
      props.actions.chartUpdateSucceeded([], props.chart.id);
      props.actions.chartRenderingSucceeded(props.chart.id);

      // Update history and controls
      addHistory();
      setLastQueriedControls(props.controls);
      return;
    }

    // Normal behavior for non-Matrixify
    props.actions.triggerQuery(true, props.chart.id);
    addHistory();
    setLastQueriedControls(props.controls);
  }, [
    props.controls,
    addHistory,
    props.actions,
    props.chart.id,
    props.form_data,
    isChartVersionPreviewActive,
    limitsOn,
    props.timeRangeLimits,
    props.timeRangeCheck,
    props.ownState,
    props.dashboardId,
  ]);

  const handleKeydown = useCallback(
    (event: KeyboardEvent) => {
      const controlOrCommand = event.ctrlKey || event.metaKey;
      if (controlOrCommand) {
        const isEnter = event.key === 'Enter' || event.keyCode === 13;
        if (isEnter) {
          limitsRun.noteRunShortcut(hasControlErrors, isChartLoading);
        }
        // Match the Run button, which is disabled while any control has
        // validation errors and swapped for Stop while the chart is loading
        if (isEnter && !hasControlErrors && !isChartLoading) {
          onQuery();
        }
        // Note: Ctrl+S save functionality removed due to type incompatibilities
        // between Slice types. Use the save button instead.
      }
    },
    [onQuery, hasControlErrors, isChartLoading, limitsOn, props.timeRangeCheck],
  );

  const { onUserQuery, onUserCachedQuery } = useExploreUserRuns({
    props,
    run: limitsRun,
    onQuery,
  });

  function onStop() {
    // Abort the in-flight HTTP request so the UI stops waiting immediately.
    if (props.chart?.queryController) {
      props.chart.queryController.abort();
    }

    // Aborting only drops the response; the database keeps executing the query.
    // Ask the backend to cancel it too (see `stopChartQuery`). Query B uses a
    // distinct client id, so Stop has to cancel both halves of a two-dataset
    // chart.
    const clientIds = [
      props.chart?.latestQueryId,
      props.chart?.latestSecondaryQueryId,
    ].filter((clientId): clientId is string => Boolean(clientId));
    clientIds.forEach(clientId => {
      stopChartQuery(clientId).catch((error: unknown) => {
        logging.error('Failed to stop chart query', error);
        props.addDangerToast(t('Failed to stop query.'));
      });
    });
  }

  // Leaving Explore (closing the tab, reloading, or navigating elsewhere in
  // the app) while the chart is still loading would otherwise leave its query
  // running in the database with nobody waiting for the result, so stop it the
  // same way the Stop button does. A run is in flight from CHART_UPDATE_STARTED
  // (which clears `chartUpdateEndTime`) until it succeeds, fails or stops;
  // 'loading' alone also covers a queued trigger that still carries the
  // previous, finished run's id. The ref keeps the listeners below reading the
  // current run without re-registering them on every render.
  const runningQueryRef = useRef<{
    clientId?: string;
    secondaryClientId?: string;
    controller?: AbortController | null;
  } | null>(null);
  runningQueryRef.current =
    isChartLoading && props.chart.chartUpdateEndTime === null
      ? {
          clientId: props.chart.latestQueryId,
          secondaryClientId: props.chart.latestSecondaryQueryId,
          controller: props.chart.queryController,
        }
      : null;

  // `pagehide` also fires when the page enters the back/forward cache. If the
  // browser later restores it, the chart would sit at "Updating chart was
  // stopped" with nothing re-running it, so remember that leaving stopped a
  // run and re-run it on a `pageshow` with `persisted` set. The unmount
  // cleanup sets the flag too, but it also removes the `pageshow` listener,
  // so only a `pagehide` stop can lead to a re-run.
  const queryStoppedOnLeaveRef = useRef(false);
  const rerunChartRef = useRef<() => void>(() => {});
  // Reassigned every render so the listener sees the current controls and
  // gate. The re-run goes through the same checks as the mount run: the
  // chart posts the current controls, which may have changed since the run
  // that was stopped.
  rerunChartRef.current = () => {
    if (hasControlErrors) {
      return;
    }
    if (limitsOn) {
      // marks the controls as queried when the held run goes out
      props.actions.setTimeRangeRunOnValid('mount');
      return;
    }
    props.actions.triggerQuery(true, props.chart.id);
    setLastQueriedControls(props.controls);
  };

  useEffect(() => {
    const stopRunningQuery = () => {
      const running = runningQueryRef.current;
      if (!running) {
        return;
      }
      runningQueryRef.current = null;
      queryStoppedOnLeaveRef.current = true;
      running.controller?.abort();
      [running.clientId, running.secondaryClientId]
        .filter((clientId): clientId is string => Boolean(clientId))
        .forEach(clientId => {
          // keepalive lets the request finish after the page is gone
          stopChartQuery(clientId, { keepalive: true }).catch(
            (error: unknown) => {
              logging.error('Failed to stop chart query', error);
            },
          );
        });
    };
    const rerunAfterRestore = (event: PageTransitionEvent) => {
      if (event.persisted && queryStoppedOnLeaveRef.current) {
        queryStoppedOnLeaveRef.current = false;
        rerunChartRef.current();
      }
    };
    window.addEventListener('pagehide', stopRunningQuery);
    window.addEventListener('pageshow', rerunAfterRestore);
    return () => {
      window.removeEventListener('pagehide', stopRunningQuery);
      window.removeEventListener('pageshow', rerunAfterRestore);
      stopRunningQuery();
    };
  }, []);

  function toggleCollapse() {
    setIsCollapsed(!isCollapsed);
  }

  useComponentDidMount(() => {
    props.actions.logEvent(
      LOG_ACTIONS_MOUNT_EXPLORER,
      props.slice?.slice_id
        ? {
            slice_id: props.slice.slice_id,
          }
        : {},
    );
  });

  // a pending update would run against whatever chart the user moved on to
  useEffect(() => () => updateHistory.cancel(), []);

  useChangeEffect(tabId, (previous, current) => {
    if (current) {
      addHistory({ isReplace: true });
    }
  });

  const previousHandleKeyDown = usePrevious(handleKeydown);
  useEffect(() => {
    if (previousHandleKeyDown) {
      window.removeEventListener('keydown', previousHandleKeyDown);
    }
    document.addEventListener('keydown', handleKeydown);
    return () => {
      document.removeEventListener('keydown', handleKeydown);
    };
  }, [handleKeydown, previousHandleKeyDown]);

  useEffect(() => {
    if (wasDynamicPluginLoading && !isDynamicPluginLoading) {
      // reload the controls now that we actually have the control config
      props.actions.dynamicPluginControlsReady();
    }
  }, [isDynamicPluginLoading]);

  useEffect(() => {
    if (limitsOn) {
      if (!hasControlErrors) {
        props.actions.setTimeRangeRunOnValid('mount');
      }
      return;
    }
    if (!hasControlErrors) {
      props.actions.triggerQuery(true, props.chart.id);
    }
  }, []);

  const limitsRejection = useExploreRunOnValid({
    props,
    run: limitsRun,
    hasControlErrors,
    onQuery,
    setLastQueriedControls,
  });

  const reRenderChart = useCallback(
    (controlsChanged?: string[]) => {
      const newQueryFormData = controlsChanged
        ? {
            ...props.chart.latestQueryFormData,
            ...getFormDataFromControls(pick(props.controls, controlsChanged)),
          }
        : getFormDataFromControls(props.controls);
      props.actions.updateQueryFormData(newQueryFormData, props.chart.id);
      props.actions.renderTriggered(new Date().getTime(), props.chart.id);
      if (!restoringFromHistory.current) {
        // an entry for a state we just stepped back to would break the next Back
        addHistory();
      }
    },
    [
      addHistory,
      props.actions,
      props.chart.id,
      props.chart.latestQueryFormData,
      props.controls,
    ],
  );

  // Explore's own entries carry the chart state they were pushed with, so a POP
  // into one is an undo/redo: apply it and re-query in place, which is also why
  // ExplorePage skips its reload for them.
  useEffect(
    () =>
      history.listen((loc: Location, action: Action) => {
        const chartState = getChartStateFromHistoryState(loc.state);
        if (
          action !== 'POP' ||
          !chartState ||
          !isSameChartState(chartState, restoreTarget)
        ) {
          return;
        }
        restoringFromHistory.current = true;
        props.actions.setExploreControls(chartState);
        if (limitsOn) {
          // The restored controls are checked on the next render; this
          // closure still holds the previous ones.
          props.actions.setTimeRangeRunOnValid('mount');
          return;
        }
        props.actions.triggerQuery(true, props.chart.id);
      }),
    [history, restoreTarget, props.actions, props.chart.id, limitsOn],
  );

  // effect to run when controls change
  useEffect(() => {
    if (
      previousControls &&
      props.chart.latestQueryFormData.viz_type === props.controls.viz_type.value
    ) {
      if (
        props.controls.datasource &&
        (previousControls.datasource == null ||
          props.controls.datasource.value !== previousControls.datasource.value)
      ) {
        Promise.resolve()
          .then(() =>
            props.actions.fetchDatasourceMetadata(props.form_data.datasource),
          )
          .catch(() => {
            props.addDangerToast(t('Failed to load datasource metadata'));
          });
      }

      const changedControlKeys = Object.keys(props.controls).filter(
        key =>
          typeof previousControls[key] !== 'undefined' &&
          !areObjectsEqual(
            props.controls[key].value,
            previousControls[key].value,
          ),
      );

      if (changedControlKeys.includes('tooltip_contents')) {
        const tooltipContentsValue = props.controls.tooltip_contents?.value;
        const tooltipContents = Array.isArray(tooltipContentsValue)
          ? tooltipContentsValue
          : [];
        const currentTemplateValue = props.controls.tooltip_template?.value;
        const currentTemplate =
          typeof currentTemplateValue === 'string' ? currentTemplateValue : '';

        if (tooltipContents.length > 0) {
          const getFieldName = (
            item:
              | string
              | {
                  item_type?: string;
                  column_name?: string;
                  metric_name?: string;
                  label?: string;
                },
          ): string | null => {
            if (typeof item === 'string') return item;
            if (item?.item_type === 'column') return item.column_name ?? null;
            if (item?.item_type === 'metric') {
              return item.metric_name || item.label || null;
            }
            return null;
          };

          const vizType = props.form_data?.viz_type || '';
          const isAggregatedChart = isAggregatedChartType(vizType);

          const DEFAULT_TOOLTIP_LIMIT = 10; // Maximum number of values to show in aggregated tooltips

          const fieldNames = tooltipContents
            .map(getFieldName)
            .filter((name): name is string => Boolean(name));
          const missingVariables = fieldNames.filter(
            (fieldName: string) =>
              !currentTemplate.includes(`{{ ${fieldName} }}`) &&
              !currentTemplate.includes(`{{ limit ${fieldName}`),
          );

          if (missingVariables.length > 0) {
            const newVariables = missingVariables.map((fieldName: string) => {
              const item = tooltipContents[fieldNames.indexOf(fieldName)];
              const isColumn =
                (typeof item === 'object' && item?.item_type === 'column') ||
                typeof item === 'string';

              if (isAggregatedChart && isColumn) {
                return `{{ limit ${fieldName} ${DEFAULT_TOOLTIP_LIMIT} }}`;
              }
              return `{{ ${fieldName} }}`;
            });
            const updatedTemplate =
              currentTemplate +
              (currentTemplate ? ' ' : '') +
              newVariables.join(' ');

            props.actions.setControlValue(
              'tooltip_template',
              updatedTemplate,
              undefined,
              { programmatic: true },
            );
          }
        }
      }

      // Automatically set axis title margins when titles are added or removed.
      // Debounced (see xAxisTitleMarginTimeoutRef above): only the value that's
      // still current once the debounce elapses gets applied, so a value that's
      // merely passing through on its way to something else is ignored.
      (['x', 'y'] as const).forEach(axis => {
        const titleKey = `${axis}_axis_title`;
        const marginKey = `${axis}_axis_title_margin`;
        if (!changedControlKeys.includes(titleKey)) return;
        const timeoutRef =
          axis === 'x'
            ? xAxisTitleMarginTimeoutRef
            : yAxisTitleMarginTimeoutRef;
        if (timeoutRef.current) {
          clearTimeout(timeoutRef.current);
        }
        // Snapshot the state the adjustment was scheduled against. If the
        // user picks a margin, a history entry is restored, or the viz type
        // changes inside the window, the adjustment no longer applies.
        const scheduledMargin = props.controls[marginKey]?.value;
        const scheduledVizType = props.controls.viz_type?.value;
        timeoutRef.current = setTimeout(() => {
          const latest = latestControlsRef.current;
          if (
            latest.viz_type?.value !== scheduledVizType ||
            !areObjectsEqual(latest[marginKey]?.value, scheduledMargin)
          ) {
            return;
          }
          const title = latest[titleKey]?.value || '';
          const currentMargin = Number(latest[marginKey]?.value ?? 0);

          if (title && currentMargin < 30) {
            props.actions.setControlValue(marginKey, 30, undefined, {
              programmatic: true,
            });
          } else if (!title && currentMargin !== 0) {
            props.actions.setControlValue(marginKey, 0, undefined, {
              programmatic: true,
            });
          }
        }, Constants.FAST_DEBOUNCE);
      });

      // this should also be handled by the actions that are actually changing the controls
      const displayControlsChanged = changedControlKeys.filter(
        key => props.controls[key].renderTrigger,
      );
      if (displayControlsChanged.length > 0) {
        reRenderChart(displayControlsChanged);
      }
    }
  }, [props.controls, props.ownState]);

  useEffect(
    () => () => {
      if (xAxisTitleMarginTimeoutRef.current) {
        clearTimeout(xAxisTitleMarginTimeoutRef.current);
      }
      if (yAxisTitleMarginTimeoutRef.current) {
        clearTimeout(yAxisTitleMarginTimeoutRef.current);
      }
    },
    [],
  );

  // With limits, the held run marks controls as queried only when it runs.
  // Runs after the effect above so that one still sees the restore.
  useEffect(() => {
    if (restoringFromHistory.current) {
      restoringFromHistory.current = false;
      if (!limitsOn) {
        setLastQueriedControls(props.controls);
      }
    }
  }, [props.controls]);

  const chartIsStale = useMemo(() => {
    if (lastQueriedControls) {
      const { controls } = props;
      const changedControlKeys = Object.keys(controls).filter(key => {
        const lastControl = lastQueriedControls[key];
        if (typeof lastControl === 'undefined') {
          return false;
        }
        const { value: value1 } = controls[key];
        const { value: value2 } = lastControl;
        if (isObjectLike(value1) && isObjectLike(value2)) {
          return !areObjectsEqual(value1, value2, {
            ignoreFields: ['datasourceWarning'],
          });
        }
        return !isEqual(value1, value2);
      });

      return changedControlKeys.some(
        key =>
          !props.controls[key].renderTrigger &&
          !props.controls[key].dontRefreshOnChange,
      );
    }
    return false;
  }, [lastQueriedControls, props.controls]);

  useChangeEffect(props.saveAction, () => {
    if (
      props.saveAction &&
      ['saveas', 'overwrite'].includes(props.saveAction)
    ) {
      onQuery();
      addHistory({ isReplace: true });
      props.actions.setSaveAction(null);
    }
  });

  const previousOwnState = usePrevious(props.ownState);
  useEffect(() => {
    // clientView (export snapshot) and chartState (AG Grid column/sort/filter
    // state read on mount) are folded into ownState but aren't query-affecting;
    // excluding them here is what the dashboard-side getRelevantDataMask does
    // for the same reason - see src/dashboard/util/activeAllDashboardFilters.ts.
    const strip = (s: JsonObject | undefined) =>
      omit(s && typeof s === 'object' ? s : {}, ['clientView', 'chartState']);
    if (!isEqual(strip(previousOwnState), strip(props.ownState))) {
      onQuery();
      reRenderChart();
    }
  }, [props.ownState]);

  if (chartIsStale) {
    props.actions.logEvent(LOG_ACTIONS_CHANGE_EXPLORE_CONTROLS, {});
  }

  const errorMessage = useMemo(() => {
    // Include all controls with validation errors (for button disabling)
    const controlsWithErrors = Object.values(props.controls).filter(
      control =>
        control.validationErrors && control.validationErrors.length > 0,
    );
    if (controlsWithErrors.length === 0) {
      return null;
    }

    const errorMessages = controlsWithErrors.map(
      control => control.validationErrors,
    );
    const uniqueErrorMessages = [...new Set(errorMessages.flat())];

    const errors = uniqueErrorMessages
      .map(message => {
        const matchingLabels = controlsWithErrors
          .filter(control => control.validationErrors?.includes(message))
          .map(control =>
            typeof control.label === 'function'
              ? control.label(
                  props.exploreState as unknown as ControlPanelState,
                  control,
                )
              : control.label,
          );
        return [matchingLabels, message];
      })
      .map(([labels, message]) => (
        <div key={message}>
          {labels.length > 1 ? t('Controls labeled ') : t('Control labeled ')}
          <strong>{` ${labels.join(', ')}`}</strong>
          <span>: {message}</span>
        </div>
      ));

    let errorMessage;
    if (errors.length > 0) {
      errorMessage = <div style={{ textAlign: 'left' }}>{errors}</div>;
    }
    return errorMessage;
  }, [props.controls]);

  const {
    buttonErrorMessage,
    timeRangeBusy,
    timeRangeFailed,
    timeRangeReason,
    checkRetrying,
    rejectionRetryShown,
    onTimeRangeRetry,
    timeRangeDescribedBy,
  } = useExploreTimeRangeStatus({
    props,
    run: limitsRun,
    rejection: limitsRejection,
    errorMessage,
  });

  // Error message for Data tab only (excludes matrixify controls)
  const dataTabErrorMessage = useMemo(() => {
    const controlsWithErrors = Object.values(props.controls).filter(
      control =>
        control.validationErrors &&
        control.validationErrors.length > 0 &&
        control.tabOverride !== 'matrixify', // Exclude matrixify controls from Data tab
    );
    if (controlsWithErrors.length === 0) {
      return null;
    }

    const errorMessages = controlsWithErrors.map(
      control => control.validationErrors,
    );
    const uniqueErrorMessages = [...new Set(errorMessages.flat())];

    const errors = uniqueErrorMessages
      .map(message => {
        const matchingLabels = controlsWithErrors
          .filter(control => control.validationErrors?.includes(message))
          .map(control =>
            typeof control.label === 'function'
              ? control.label(
                  props.exploreState as unknown as ControlPanelState,
                  control,
                )
              : control.label,
          );
        return [matchingLabels, message];
      })
      .map(([labels, message]) => (
        <div key={message}>
          {labels.length > 1 ? t('Controls labeled ') : t('Control labeled ')}
          <strong>{` ${labels.join(', ')}`}</strong>
          <span>: {message}</span>
        </div>
      ));

    let dataTabErrorMessage;
    if (errors.length > 0) {
      dataTabErrorMessage = (
        <div
          css={css`
            text-align: 'left';
          `}
        >
          {errors}
        </div>
      );
    }
    return dataTabErrorMessage;
  }, [props.controls]);

  const chartPanel = useMemo(
    () => (
      <ExploreChartPanel
        queryFormData={queryFormData}
        isQueryAllowed={limitsOn ? isQueryAllowed : undefined}
        timeRangeBusy={timeRangeBusy && !checkRetrying}
        timeRangeFailed={timeRangeFailed || checkRetrying}
        timeRangeRetrying={!!props.timeRangeLimits?.refreshing || checkRetrying}
        onTimeRangeRetry={onTimeRangeRetry}
        onTimeRangeReasonRetry={
          rejectionRetryShown ? onTimeRangeRetry : undefined
        }
        timeRangeReason={timeRangeReason}
        samplesDashboardId={limitsOn ? props.dashboardId : undefined}
        actions={{
          setForceQuery: props.actions.setForceQuery,
          postChartFormData: limitsOn
            ? onUserCachedQuery
            : props.actions.postChartFormData,
          updateQueryFormData: props.actions.updateQueryFormData,
          setControlValue: (
            controlName: string,
            value: any,
            _chartId: number,
          ) => props.actions.setControlValue(controlName, value),
        }}
        can_overwrite={props.can_overwrite}
        can_download={props.can_download}
        datasource={props.datasource}
        dashboardId={props.dashboardId}
        column_formats={props.column_formats ?? undefined}
        containerId={props.containerId}
        isStarred={props.isStarred}
        slice={props.slice ?? undefined}
        sliceName={props.sliceName ?? undefined}
        table_name={props.table_name}
        vizType={props.vizType ?? ''}
        form_data={props.form_data}
        ownState={props.ownState}
        standalone={props.standalone}
        force={props.force}
        timeout={props.timeout}
        chart={props.chart}
        triggerRender={props.triggerRender}
        errorMessage={dataTabErrorMessage}
        chartIsStale={chartIsStale}
        onQuery={limitsOn ? onUserQuery : onQuery}
        exploreState={props.exploreState}
      />
    ),
    [
      props,
      chartIsStale,
      dataTabErrorMessage,
      onQuery,
      queryFormData,
      limitsOn,
      isQueryAllowed,
      timeRangeBusy,
      timeRangeFailed,
      checkRetrying,
      onTimeRangeRetry,
      rejectionRetryShown,
      timeRangeReason,
      onUserCachedQuery,
      onUserQuery,
    ],
  );

  if (props.standalone === ExploreStandaloneMode.HideNav) {
    return chartPanel;
  }

  return (
    <ExploreContainer>
      <ConnectedExploreChartHeader
        // eslint-disable-next-line @typescript-eslint/no-explicit-any -- Combined actions type is compatible at runtime
        actions={props.actions as any}
        canOverwrite={props.can_overwrite}
        canDownload={props.can_download}
        dashboardId={props.dashboardId}
        colorScheme={props.dashboardColorScheme}
        isStarred={props.isStarred}
        slice={props.slice}
        sliceName={props.sliceName ?? undefined}
        table_name={props.table_name}
        formData={props.form_data}
        chart={props.chart}
        ownState={props.ownState}
        user={props.user}
        saveDisabled={
          !!buttonErrorMessage || props.chart.chartStatus === 'loading'
        }
        saveDescribedBy={timeRangeDescribedBy}
        metadata={props.metadata}
        isSaveModalVisible={props.isSaveModalVisible}
      />
      <ExplorePanelContainer id="explore-container">
        <Global
          styles={css`
            .navbar {
              margin-bottom: 0;
            }
            body {
              height: 100vh;
              max-height: 100vh;
              overflow: hidden;
            }
            #app-menu,
            #app {
              flex: 1 1 auto;
            }
            #app {
              flex-basis: 100%;
              overflow: hidden;
              height: 100%;
            }
            #app-menu {
              flex-shrink: 0;
            }
          `}
        />
        <Resizable
          onResizeStop={(evt, direction, ref, d) => {
            setWidth(ref.getBoundingClientRect().width);
            setSidebarWidths(LocalStorageKeys.DatasourceWidth, d);
          }}
          defaultSize={{
            width: getSidebarWidths(LocalStorageKeys.DatasourceWidth),
            height: '100%',
          }}
          minWidth={defaultSidebarsWidth[LocalStorageKeys.DatasourceWidth]}
          maxWidth="33%"
          enable={{ right: true }}
          className={
            isCollapsed ? 'no-show' : 'explore-column data-source-selection'
          }
        >
          <div className="title-container">
            <span className="horizontal-text">{t('Chart Source')}</span>
            <ActionButton
              label={t('Collapse Datasource panel')}
              icon={
                <Icons.VerticalAlignTopOutlined
                  iconSize="xl"
                  css={css`
                    transform: rotate(-90deg);
                  `}
                  className="collapse-icon"
                  iconColor={theme.colorPrimary}
                />
              }
              onClick={toggleCollapse}
            />
          </div>
          <div
            data-test="explore-datasource-gate"
            aria-disabled={isChartVersionPreviewActive}
            css={css`
              height: 100%;
              ${
                isChartVersionPreviewActive
                  ? `
                  pointer-events: none;
                  opacity: 0.5;
                `
                  : ''
              }
            `}
            {...(isChartVersionPreviewActive ? { inert: '' } : {})}
          >
            {/* eslint-disable @typescript-eslint/no-explicit-any -- DataSourcePanel uses narrower types that are compatible at runtime */}
            <DataSourcePanel
              formData={props.form_data}
              datasource={props.datasource as any}
              controls={props.controls as any}
              actions={props.actions as any}
              width={width}
            />
            {/* eslint-enable @typescript-eslint/no-explicit-any */}
          </div>
        </Resizable>
        {isCollapsed ? (
          <button
            type="button"
            className="sidebar"
            css={css`
              appearance: none;
              border: none;
              background: none;
              padding: 0;
              margin: 0;
              font: inherit;
            `}
            onClick={toggleCollapse}
            data-test="open-datasource-tab"
            aria-label={t('Open Datasource tab')}
          >
            <span className="action-button">
              <Tooltip title={t('Open Datasource tab')}>
                <Icons.VerticalAlignTopOutlined
                  iconSize="xl"
                  css={css`
                    transform: rotate(90deg);
                  `}
                  className="collapse-icon"
                  iconColor={theme.colorPrimary}
                />
              </Tooltip>
            </span>
          </button>
        ) : null}
        <Resizable
          onResizeStop={(evt, direction, ref, d) =>
            setSidebarWidths(LocalStorageKeys.ControlsWidth, d)
          }
          defaultSize={{
            width: getSidebarWidths(LocalStorageKeys.ControlsWidth),
            height: '100%',
          }}
          minWidth={defaultSidebarsWidth[LocalStorageKeys.ControlsWidth]}
          maxWidth="33%"
          enable={{ right: true }}
          className="col-sm-3 explore-column controls-column"
        >
          <div
            data-test="explore-controls-gate"
            aria-disabled={isChartVersionPreviewActive}
            css={css`
              height: 100%;
              ${
                isChartVersionPreviewActive
                  ? `
                  pointer-events: none;
                  opacity: 0.5;
                `
                  : ''
              }
            `}
            // inert blocks keyboard focus too; React 18 needs the spread form
            {...(isChartVersionPreviewActive ? { inert: '' } : {})}
          >
            <ConnectedControlPanelsContainer
              exploreState={props.exploreState}
              // eslint-disable-next-line @typescript-eslint/no-explicit-any -- Combined actions type is compatible at runtime
              actions={props.actions as any}
              form_data={props.form_data}
              controls={props.controls}
              chart={
                legendNames ? { ...props.chart, legendNames } : props.chart
              }
              datasource_type={props.datasource_type}
              isDatasourceMetaLoading={props.isDatasourceMetaLoading}
              onQuery={limitsOn ? onUserQuery : onQuery}
              onStop={onStop}
              canStopQuery={props.can_add || props.can_overwrite}
              errorMessage={dataTabErrorMessage}
              buttonErrorMessage={buttonErrorMessage}
              chartIsStale={chartIsStale}
              runQueryDescribedBy={timeRangeDescribedBy}
            />
          </div>
        </Resizable>
        <div
          className={cx(
            'main-explore-content',
            isCollapsed ? 'col-sm-9' : 'col-sm-7',
          )}
          data-test="explore-chart-version-history-gate"
          // The history overlay covers the column's right edge: reserve its
          // width inside the border-box so nothing in the column sits under it
          // without changing the column's outer width. Inline, so it beats the
          // class rule.
          style={
            reservesVersionHistorySpace
              ? {
                  paddingRight:
                    VERSION_HISTORY_PANEL_WIDTH + theme.sizeUnit * 4,
                }
              : undefined
          }
        >
          {/* Inside the chart column, not above the row: above it this
              spans the data panel and the controls too, and pushes all
              three columns down. */}
          <ViewListExtension viewId={ViewLocations.explore.panel} />
          {isChartVersionPreviewActive ? (
            <Suspense fallback={null}>
              <ChartVersionPreview />
            </Suspense>
          ) : (
            <ChartLegendNamesContext.Provider
              value={canUseLegendNames ? reportLegendNames : undefined}
            >
              {chartPanel}
            </ChartLegendNamesContext.Provider>
          )}
        </div>
        {isFeatureEnabled(FeatureFlag.VersionHistory) && (
          <Suspense fallback={null}>
            <ExploreVersionHistory />
          </Suspense>
        )}
      </ExplorePanelContainer>
      {props.isSaveModalVisible && (
        <SaveModal
          addDangerToast={props.addDangerToast}
          actions={props.actions}
          form_data={props.form_data}
          sliceName={props.sliceName ?? undefined}
          dashboardId={props.dashboardId ?? null}
        />
      )}
    </ExploreContainer>
  );
}

function ExploreViewContainerWithLimits(props: ExploreViewContainerProps) {
  return (
    <ExploreTimeRangeLimitsProvider
      timeRangeLimits={props.timeRangeLimits}
      dashboardId={props.dashboardId}
    >
      <ExploreViewContainer {...props} />
    </ExploreTimeRangeLimitsProvider>
  );
}

const retainQueryModeRequirements = (
  hiddenFormData: Partial<QueryFormData> | undefined,
): string[] =>
  Object.keys(hiddenFormData ?? {}).filter(
    key => !QUERY_MODE_REQUISITES.has(key),
  );

interface SliceWithSubheader extends Slice {
  form_data?: QueryFormData & {
    subheader?: string;
    subheader_font_size?: number;
  };
}

function patchBigNumberTotalFormData(
  form_data: QueryFormData,
  slice: SliceWithSubheader | null | undefined,
): QueryFormData {
  if (
    form_data.viz_type === 'big_number_total' &&
    !form_data.subtitle &&
    slice?.form_data?.subheader
  ) {
    return { ...form_data, subtitle: slice.form_data.subheader };
  }
  return form_data;
}

function mapStateToProps(state: ExploreRootState) {
  const {
    explore,
    charts,
    common,
    impressionId,
    dataMask,
    reports,
    user,
    saveModal,
  } = state;
  const { controls, slice, datasource, metadata, hiddenFormData } = explore;
  const hasQueryMode = !!controls?.query_mode?.value;
  const fieldsToOmit = hasQueryMode
    ? retainQueryModeRequirements(hiddenFormData)
    : Object.keys(hiddenFormData ?? {});

  const controlsBasedFormData = omit(
    getFormDataFromControls(controls),
    fieldsToOmit,
  ) as QueryFormData;
  const isDeckGLChart = explore.form_data?.viz_type === 'deck_multi';

  const getDeckGLFormData = (): QueryFormData => {
    const formData = { ...controlsBasedFormData } as QueryFormData & {
      layer_filter_scope?: JsonObject;
      filter_data_mapping?: JsonObject;
    };

    if (explore.form_data?.layer_filter_scope) {
      formData.layer_filter_scope = explore.form_data
        .layer_filter_scope as JsonObject;
    }

    if (explore.form_data?.filter_data_mapping) {
      formData.filter_data_mapping = explore.form_data
        .filter_data_mapping as JsonObject;
    }

    return formData;
  };

  const form_data: QueryFormData = isDeckGLChart
    ? getDeckGLFormData()
    : controlsBasedFormData;

  const slice_id = form_data.slice_id ?? slice?.slice_id ?? 0; // 0 - unsaved chart

  // exclude clientView and metricSqlExpressions from extra_form_data;
  // metricSqlExpressions is runtime-only and must not be serialised to chart params
  const ownStateForQuery = omit(dataMask[slice_id]?.ownState, [
    'clientView',
    'metricSqlExpressions',
  ]);

  form_data.extra_form_data = mergeExtraFormData(
    { ...form_data.extra_form_data },
    {
      ...ownStateForQuery,
    },
  );
  const chart = charts[slice_id];
  const colorScheme = explore.form_data?.color_scheme;
  const ownColorScheme = explore.form_data?.own_color_scheme;
  const dashboardColorScheme = explore.form_data?.dashboard_color_scheme;

  let dashboardId: number | undefined = Number(explore.form_data?.dashboardId);
  if (Number.isNaN(dashboardId)) {
    dashboardId = undefined;
  }

  if (
    controls &&
    form_data.viz_type === 'big_number_total' &&
    slice?.form_data?.subheader &&
    (!controls.subtitle?.value || controls.subtitle.value === '')
  ) {
    controls.subtitle = {
      ...controls.subtitle,
      value: slice.form_data.subheader,
    };
    if (slice?.form_data?.subheader_font_size) {
      controls.subtitle_font_size = {
        ...controls.subtitle_font_size,
        value: slice.form_data.subheader_font_size,
      };
    }
  }

  const patchedFormData = patchBigNumberTotalFormData(form_data, slice);

  return {
    isDatasourceMetaLoading: explore.isDatasourceMetaLoading,
    datasource,
    datasource_type: datasource.type,
    datasourceId: datasource.id,
    dashboardId,
    colorScheme,
    ownColorScheme,
    dashboardColorScheme,
    controls: explore.controls,
    can_add: !!explore.can_add,
    can_download: !!explore.can_download,
    can_overwrite: !!explore.can_overwrite,
    column_formats: datasource?.column_formats ?? null,
    containerId: slice
      ? `slice-container-${slice.slice_id}`
      : 'slice-container',
    isStarred: explore.isStarred,
    slice,
    sliceName: explore.sliceName ?? slice?.slice_name ?? null,
    triggerRender: explore.triggerRender,
    form_data: patchedFormData,
    table_name: datasource.table_name,
    vizType: form_data.viz_type,
    // `explore.standalone` is the URL param coerced by getUrlParam (hydrateExplore
    // sets it), so 'true' arrives as 1 and 'false' as 0. Mode 2 is the only value
    // that keeps the editor; every other truthy mode renders chart-only, which is
    // what any truthy `standalone` did before granular modes existed. Values
    // getUrlParam cannot parse arrive as null and render normally, matching the
    // pre-existing behaviour for unparseable params.
    standalone:
      explore.standalone === ExploreStandaloneMode.HideNavShowControls
        ? ExploreStandaloneMode.HideNavShowControls
        : explore.standalone
          ? ExploreStandaloneMode.HideNav
          : ExploreStandaloneMode.None,
    force: !!explore.force,
    chart,
    timeout: common.conf.SUPERSET_WEBSERVER_TIMEOUT,
    ownState: dataMask[slice_id]?.ownState,
    impressionId,
    user,
    // ExploreRootState['explore'] is compatible with ExplorePageState['explore']
    // but has additional optional fields; casting is safe here
    exploreState: explore as unknown as ExplorePageState['explore'],
    reports,
    metadata,
    saveAction: explore.saveAction,
    isSaveModalVisible: saveModal.isVisible,
    timeRangeLimits: explore.timeRangeLimits,
    timeRangeCheck: explore.timeRangeCheck,
    timeRangeRunOnValid: explore.timeRangeRunOnValid,
  };
}

function mapDispatchToProps(dispatch: Dispatch): DispatchProps {
  const actions = {
    ...exploreActions,
    ...datasourcesActions,
    ...saveModalActions,
    ...chartActions,
    ...logActions,
    fetchDatasourceMetadata,
    ...timeRangeLimitsActions,
  };
  return {
    // eslint-disable-next-line @typescript-eslint/no-explicit-any -- Action modules export mixed types (creators + constants)
    actions: bindActionCreators(actions as any, dispatch),
  };
}

// withToasts provides toast functions (OwnProps), and connect provides StateProps & DispatchProps
// The final exported component doesn't require any external props
export default connect(
  mapStateToProps,
  mapDispatchToProps,
)(
  withToasts(memo(ExploreViewContainerWithLimits)) as ComponentType<
    Record<string, never>
  >,
);
