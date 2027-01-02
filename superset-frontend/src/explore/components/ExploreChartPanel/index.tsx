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
  useState,
  useEffect,
  useCallback,
  useLayoutEffect,
  useMemo,
  useRef,
  useTransition,
  ReactNode,
} from 'react';
import { isEqual } from 'lodash-es';
import { useDispatch, useSelector } from 'react-redux';
import Split from 'react-split';
import { t } from '@apache-superset/core/translation';
import {
  ensureIsArray,
  isFeatureEnabled,
  FeatureFlag,
  SupersetClient,
  QueryFormData,
  JsonObject,
  getExtensionsRegistry,
} from '@superset-ui/core';
import { logging } from '@apache-superset/core/utils';
import { URL_PARAMS } from 'src/constants';
import { getUrlParam } from 'src/utils/urlUtils';
import useEventCallback from 'src/hooks/useEventCallback';
import { ExploreStandaloneMode } from 'src/explore/constants';
import { Loading } from '@superset-ui/core/components';
import { css, styled, useTheme } from '@apache-superset/core/theme';
import ChartContainer from 'src/components/Chart/ChartContainer';
import { updateExploreChartState } from 'src/explore/actions/exploreActions';
import {
  createOwnStateWithChartState,
  hasChartStateConverter,
} from 'src/dashboard/util/chartStateConverter';
import {
  getItem,
  setItem,
  LocalStorageKeys,
} from 'src/utils/localStorageHelpers';
import { buildV1ChartDataPayload } from 'src/explore/exploreUtils';
import { getChartRequiredFieldsMissingMessage } from 'src/utils/getChartRequiredFieldsMissingMessage';
import type { ChartState, Datasource } from 'src/explore/types';
import type { ExploreState } from 'src/explore/reducers/exploreReducer';
import type { Slice } from 'src/types/Chart';
import LastQueriedLabel from 'src/components/LastQueriedLabel';
import { DataTablesPane } from '../DataTablesPane';
import { ChartPills } from '../ChartPills';
import { ExploreAlert } from '../ExploreAlert';
import useTimeRangeAlert, { TIME_RANGE_REASON_ID } from './useTimeRangeAlert';
import { LegacyAggregationAlert } from '../LegacyAggregationAlert';
import useResizeDetectorByObserver from './useResizeDetectorByObserver';
import StandaloneDownloadControl from './StandaloneDownloadControl';

const extensionsRegistry = getExtensionsRegistry();
const DefaultHeader: React.FC<{ children?: React.ReactNode }> = ({
  children,
}) => <>{children}</>;

export interface ExploreChartPanelProps {
  actions: {
    setForceQuery: (force: boolean) => void;
    postChartFormData: (
      formData: QueryFormData,
      force: boolean,
      timeout: number,
      chartId: number,
      dashboardId?: number,
      ownState?: JsonObject,
    ) => void;
    updateQueryFormData: (formData: QueryFormData, chartId: number) => void;
    setControlValue: (controlName: string, value: any, chartId: number) => void;
  };
  onQuery?: () => void;
  can_overwrite: boolean;
  can_download: boolean;
  datasource: Datasource;
  dashboardId?: number;
  column_formats?: Record<string, any>;
  containerId: string;
  isStarred: boolean;
  slice?: Slice;
  sliceName?: string;
  table_name?: string;
  vizType: string;
  form_data: QueryFormData;
  ownState?: JsonObject;
  standalone?: number;
  force?: boolean;
  timeout?: number;
  chartIsStale?: boolean;
  chart: ChartState;
  errorMessage?: ReactNode;
  triggerRender?: boolean;
  chartAlert?: string;
  exploreState?: JsonObject;
  // The form data the chart request sends, when it differs from `form_data`.
  queryFormData?: QueryFormData;
  // With time range limits on: whether a chart request may run now.
  isQueryAllowed?: () => boolean;
  timeRangeBusy?: boolean;
  timeRangeFailed?: boolean;
  timeRangeRetrying?: boolean;
  onTimeRangeRetry?: () => void;
  // Offered with the reason when the server refused a range the check let through.
  onTimeRangeReasonRetry?: () => void;
  // The time range reason a blocked run gets, shown in the chart area.
  timeRangeReason?: string;
  samplesDashboardId?: number;
}

type PanelSizes = [number, number];

const GUTTER_SIZE_FACTOR = 1.25;

const INITIAL_SIZES: PanelSizes = [100, 0];
const MIN_SIZES: PanelSizes = [300, 65];
const DEFAULT_SOUTH_PANE_HEIGHT_PERCENT = 40;

const Styles = styled.div<{ showSplite: boolean }>`
  display: flex;
  flex-direction: column;
  align-items: stretch;
  align-content: stretch;
  overflow: auto;
  box-shadow: none;
  height: 100%;

  & > div {
    height: 100%;
  }

  .gutter {
    border-top: 1px solid ${({ theme }) => theme.colorBorder};
    border-bottom: 1px solid ${({ theme }) => theme.colorBorder};
    width: ${({ theme }) => theme.sizeUnit * 9}px;
    margin: ${({ theme }) => theme.sizeUnit * GUTTER_SIZE_FACTOR}px auto;
  }

  .gutter.gutter-vertical {
    display: ${({ showSplite }) => (showSplite ? 'block' : 'none')};
    cursor: row-resize;
  }
`;

const EMPTY_OBJECT: Record<string, never> = {};

const ExploreChartPanel = ({
  chart,
  slice,
  sliceName,
  vizType,
  ownState,
  triggerRender,
  force,
  datasource,
  errorMessage,
  form_data: formData,
  dashboardId,
  onQuery,
  actions,
  timeout,
  standalone,
  chartIsStale,
  chartAlert,
  can_download: canDownload,
  queryFormData: requestFormData,
  isQueryAllowed,
  timeRangeBusy,
  timeRangeFailed,
  timeRangeRetrying,
  onTimeRangeRetry,
  onTimeRangeReasonRetry,
  timeRangeReason,
  samplesDashboardId,
}: ExploreChartPanelProps) => {
  const requestOrFormData = requestFormData ?? formData;
  // The form data rebuilt from the registered controls drops
  // `dashboardId` (it is not a control), so a dashboard-bound Explore
  // session would send an unbound chart-data request and a dashboard
  // viewer would be denied. Add it back for the query, the way
  // addHistory does for the stored form data.
  const incomingFormData = useMemo(
    () =>
      dashboardId && requestOrFormData
        ? { ...requestOrFormData, dashboardId }
        : requestOrFormData,
    [dashboardId, requestOrFormData],
  );
  // form_data is rebuilt on every store update. Keep the previous object while
  // its contents are unchanged, so an unrelated update leaves the chart alone.
  // Each incoming object is compared once. Stabilizing the dashboard-bound
  // form data keeps the chart query carrying `dashboardId` for a dashboard
  // viewer.
  const chartFormDataRef = useRef({
    incoming: incomingFormData,
    stable: incomingFormData,
  });
  if (chartFormDataRef.current.incoming !== incomingFormData) {
    const { stable } = chartFormDataRef.current;
    chartFormDataRef.current = {
      incoming: incomingFormData,
      stable: isEqual(stable, incomingFormData) ? stable : incomingFormData,
    };
  }
  const chartFormData = chartFormDataRef.current.stable;

  const theme = useTheme();
  const dispatch = useDispatch();
  const showDownload = getUrlParam(URL_PARAMS.showDownload);
  const gutterMargin = theme.sizeUnit * GUTTER_SIZE_FACTOR;
  const gutterHeight = theme.sizeUnit * GUTTER_SIZE_FACTOR;

  const chartState = useSelector(
    (state: { explore?: ExploreState }) =>
      state.explore?.chartStates?.[chart.id],
  );

  const handleChartStateChange = useCallback(
    (chartStateArg: JsonObject) => {
      if (hasChartStateConverter(vizType)) {
        dispatch(updateExploreChartState(chart.id, chartStateArg));
      }
    },
    [dispatch, chart.id, vizType],
  );

  const mergedOwnState = useMemo(
    () =>
      createOwnStateWithChartState(
        ownState || EMPTY_OBJECT,
        chartState as { state?: JsonObject } | undefined,
        vizType,
      ),
    [ownState, chartState, vizType],
  );

  const {
    ref: chartPanelRef,
    width: chartPanelWidth,
    height: chartPanelHeight,
  } = useResizeDetectorByObserver();

  const ChartHeaderExtension =
    extensionsRegistry.get('explore.chart.header') ?? DefaultHeader;
  const [splitSizes, setSplitSizes] = useState<PanelSizes>(
    isFeatureEnabled(FeatureFlag.DatapanelClosedByDefault)
      ? INITIAL_SIZES
      : getItem(LocalStorageKeys.ChartSplitSizes, INITIAL_SIZES),
  );
  const [showSplite, setShowSplit] = useState(
    isFeatureEnabled(FeatureFlag.DatapanelClosedByDefault)
      ? false
      : getItem(LocalStorageKeys.IsDatapanelOpen, false),
  );

  // added boolean column to below show boolean so that the errors aren't overlapping
  const showAlertBanner =
    !chartAlert &&
    chartIsStale &&
    chart.chartStatus !== 'failed' &&
    ensureIsArray(chart.queriesResponse).length > 0;

  const updateQueryContext = useCallback(
    async function fetchChartData() {
      if (slice && slice.query_context === null && slice.form_data) {
        const queryContext = await buildV1ChartDataPayload({
          formData: slice.form_data,
          force,
          resultFormat: 'json',
          resultType: 'full',
          setDataMask: undefined,
          ownState: undefined,
        });

        await SupersetClient.put({
          endpoint: `/api/v1/chart/${slice.slice_id}`,
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            query_context: JSON.stringify(queryContext),
            query_context_generation: true,
            // The chart state this context was built from: the server refuses
            // the save if the chart changed since (for example, a version
            // restore), so a context built from older settings is not stored.
            ...(slice.changed_on && {
              query_context_basis_changed_on: slice.changed_on,
            }),
          }),
        });
      }
    },
    [slice],
  );

  useEffect(() => {
    updateQueryContext().catch(async error => {
      // Best-effort backfill; the chart renders either way. A 403 (no write
      // access, or a managed chart) and a chart that changed after this
      // context was built are expected, so they stay at debug. Any other 422
      // means the context itself was rejected.
      const message = 'Skipped background query context backfill';
      const body =
        error?.status === 422 && typeof error.clone === 'function'
          ? await error
              .clone()
              .json()
              .catch(() => undefined)
          : undefined;
      if (
        error?.status === 403 ||
        body?.reason === 'query_context_basis_changed'
      ) {
        logging.debug(message, error);
      } else {
        logging.warn(message, error);
      }
    });
  }, [updateQueryContext]);

  useEffect(() => {
    setItem(LocalStorageKeys.ChartSplitSizes, splitSizes);
  }, [splitSizes]);

  const onDragEnd = useCallback((sizes: PanelSizes) => {
    setSplitSizes(sizes);
  }, []);

  const refreshCachedQuery = useCallback(() => {
    if (isQueryAllowed && !isQueryAllowed()) {
      return;
    }
    actions.setForceQuery(true);
    actions.postChartFormData(
      chartFormData,
      true,
      timeout ?? 0,
      chart.id,
      undefined,
      ownState,
    );
    actions.updateQueryFormData(chartFormData, chart.id);
  }, [actions, chart.id, chartFormData, isQueryAllowed, ownState, timeout]);

  const nothingRendered = ensureIsArray(chart.queriesResponse).length === 0;
  const chartShown = !(timeRangeFailed && nothingRendered);
  const withTimeRangeAlert = useTimeRangeAlert({
    failed: timeRangeFailed,
    retrying: timeRangeRetrying,
    onRetry: onTimeRangeRetry,
  });

  const onCollapseChange = useCallback((isOpen: boolean) => {
    let splitSizes: PanelSizes;
    if (!isOpen) {
      splitSizes = INITIAL_SIZES;
    } else {
      splitSizes = [
        100 - DEFAULT_SOUTH_PANE_HEIGHT_PERCENT,
        DEFAULT_SOUTH_PANE_HEIGHT_PERCENT,
      ];
    }
    setSplitSizes(splitSizes);
    setShowSplit(isOpen);
  }, []);

  // Both are rebuilt by the parent along with form_data. Stable wrappers keep
  // them from redrawing the chart, and always call the latest version.
  const setChartControlValue = useEventCallback(
    (name: string, value: unknown) =>
      actions.setControlValue(name, value, chart.id),
  );
  const handleQuery = useEventCallback(() => onQuery?.());

  // Everything the chart is drawn from. A control change re-renders this whole
  // page, and the chart is the expensive part: the plugin transforms its data
  // while rendering and redraws in an effect. A change that only redraws the
  // chart (a display control, a query response, a resize) reaches it through a
  // transition, so the control panel commits first and the chart re-renders at
  // low priority, where a newer change can interrupt it.
  // Wrapping the dispatches in startTransition would not do this: react-redux
  // reads the store through useSyncExternalStore, which renders store updates
  // synchronously even inside a transition. Moving the props through local
  // state works for any store, because nothing under ChartContainer reads the
  // chart state from the store itself.
  const chartContainerProps = useMemo(
    () => ({
      sliceName,
      width: chartPanelWidth,
      height: chartPanelHeight,
      ownState: mergedOwnState,
      annotationData: chart.annotationData,
      chartId: chart.id,
      triggerRender,
      force,
      datasource,
      errorMessage,
      formData: chartFormData,
      latestQueryFormData: chart.latestQueryFormData,
      onQuery: handleQuery,
      queriesResponse: chart.queriesResponse,
      chartIsStale,
      setControlValue: setChartControlValue,
      timeout,
      triggerQuery: chart.triggerQuery,
      vizType,
      onChartStateChange: handleChartStateChange,
      chartAlert: chart.chartAlert || undefined,
      chartStackTrace: chart.chartStackTrace || undefined,
      chartStatus: chart.chartStatus || undefined,
    }),
    [
      chart.annotationData,
      chart.chartAlert,
      chart.chartStackTrace,
      chart.chartStatus,
      chart.id,
      chart.latestQueryFormData,
      chart.queriesResponse,
      chart.triggerQuery,
      chartIsStale,
      chartPanelHeight,
      chartPanelWidth,
      datasource,
      errorMessage,
      chartFormData,
      force,
      handleChartStateChange,
      handleQuery,
      mergedOwnState,
      setChartControlValue,
      sliceName,
      timeout,
      triggerRender,
      vizType,
    ],
  );
  const [renderedChartProps, setRenderedChartProps] =
    useState(chartContainerProps);
  const [isChartUpdatePending, startChartUpdate] = useTransition();
  useLayoutEffect(() => {
    if (chartContainerProps === renderedChartProps) {
      return;
    }
    // A query starts from Chart's props, so a change that starts or settles
    // one stays urgent: the query runs with the form data it was asked for,
    // never with a later edit that a pending transition picked up. Entering
    // the loading state stays urgent too, because the chart reports that its
    // next response has rendered only after it has seen the loading state.
    if (
      chartContainerProps.triggerQuery ||
      renderedChartProps.triggerQuery ||
      (chartContainerProps.chartStatus === 'loading' &&
        renderedChartProps.chartStatus !== 'loading')
    ) {
      setRenderedChartProps(chartContainerProps);
    } else {
      startChartUpdate(() => setRenderedChartProps(chartContainerProps));
    }
    // renderedChartProps is read, not reacted to: it only changes here.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chartContainerProps]);

  const renderChart = useCallback(() => {
    const { width, height, ...rest } = renderedChartProps;
    return (
      <div
        css={css`
          min-height: 0;
          flex: 1;
          overflow: hidden;
          opacity: ${isChartUpdatePending ? 0.6 : 1};
          /* Dim the chart only when its update takes a noticeable time. */
          transition: ${
            isChartUpdatePending
              ? `opacity ${theme.motionDurationMid} ${theme.motionDurationMid}`
              : 'none'
          };
        `}
        ref={chartPanelRef}
        aria-busy={timeRangeBusy || isChartUpdatePending}
        data-test="explore-chart-panel-body"
      >
        {timeRangeBusy &&
          nothingRendered &&
          chart.chartStatus !== 'loading' && <Loading />}
        {chartShown && width && height && (
          <ChartContainer {...rest} width={Math.floor(width)} height={height} />
        )}
      </div>
    );
  }, [
    chart.chartStatus,
    chartPanelRef,
    chartShown,
    isChartUpdatePending,
    nothingRendered,
    renderedChartProps,
    theme.motionDurationMid,
    timeRangeBusy,
  ]);

  const panelBody = useMemo(
    () => (
      <div
        className="panel-body"
        css={css`
          display: flex;
          flex-direction: column;
          padding-top: ${theme.sizeUnit * 2}px;
        `}
      >
        {vizType === 'pivot_table_v2' && (
          <LegacyAggregationAlert sliceId={slice?.slice_id} />
        )}
        {withTimeRangeAlert(
          <>
            {(timeRangeReason || showAlertBanner) && (
              <ExploreAlert
                title={
                  timeRangeReason
                    ? t('Time range not allowed')
                    : errorMessage
                      ? t('Required control values have been removed')
                      : t('Your chart is not up to date')
                }
                bodyText={
                  timeRangeReason ? (
                    <span id={TIME_RANGE_REASON_ID}>{timeRangeReason}</span>
                  ) : errorMessage ? (
                    getChartRequiredFieldsMissingMessage(false)
                  ) : (
                    <span>
                      {t(
                        'You updated the values in the control panel, but the chart was not updated automatically. Run the query by clicking on the "Update chart" button or',
                      )}{' '}
                      <button
                        type="button"
                        onClick={onQuery}
                        css={css`
                          appearance: none;
                          border: none;
                          background: none;
                          padding: 0;
                          font: inherit;
                          color: inherit;
                          cursor: pointer;
                        `}
                      >
                        {t('click here')}
                      </button>
                      .
                    </span>
                  )
                }
                primaryButtonText={
                  timeRangeReason && onTimeRangeReasonRetry
                    ? t('Retry')
                    : undefined
                }
                primaryButtonAction={onTimeRangeReasonRetry}
                primaryButtonLoading={timeRangeRetrying}
                type="warning"
                css={theme => css`
                  margin: 0 0 ${theme.sizeUnit * 4}px 0;
                `}
              />
            )}
            <ChartHeaderExtension
              chartId={chart.id}
              queriesResponse={chart.queriesResponse}
              sliceFormData={slice?.form_data ?? null}
              queryFormData={formData}
              lastRendered={chart.lastRendered}
              latestQueryFormData={chart.latestQueryFormData}
              chartUpdateEndTime={chart.chartUpdateEndTime ?? 0}
              chartUpdateStartTime={chart.chartUpdateStartTime}
              queryController={chart.queryController}
              triggerQuery={chart.triggerQuery}
            >
              <ChartPills
                chartUpdateStartTime={chart.chartUpdateStartTime}
                chartUpdateEndTime={chart.chartUpdateEndTime ?? 0}
                refreshCachedQuery={refreshCachedQuery}
                rowLimit={formData?.row_limit ?? 0}
                {...(chart.queriesResponse && {
                  queriesResponse: chart.queriesResponse,
                })}
                {...(chart.chartStatus && { chartStatus: chart.chartStatus })}
                hideRowCount={
                  formData?.matrixify_enable === true &&
                  ((formData?.matrixify_mode_rows !== undefined &&
                    formData?.matrixify_mode_rows !== 'disabled') ||
                    (formData?.matrixify_mode_columns !== undefined &&
                      formData?.matrixify_mode_columns !== 'disabled'))
                }
                formData={formData}
              />
            </ChartHeaderExtension>
          </>,
        )}
        {renderChart()}
        {!chart.chartStatus || chart.chartStatus !== 'loading' ? (
          <div
            css={css`
              display: flex;
              justify-content: flex-end;
              padding-top: ${theme.sizeUnit * 2}px;
            `}
          >
            <LastQueriedLabel
              queriedDttm={chart.queriesResponse?.[0]?.queried_dttm ?? null}
            />
          </div>
        ) : null}
      </div>
    ),
    [
      vizType,
      slice?.slice_id,
      showAlertBanner,
      errorMessage,
      onQuery,
      chart.queriesResponse,
      chart.chartStatus,
      chart.chartUpdateStartTime,
      chart.chartUpdateEndTime,
      refreshCachedQuery,
      formData?.row_limit,
      formData?.matrixify_mode_rows,
      formData?.matrixify_mode_columns,
      renderChart,
      theme.sizeUnit,
      timeRangeReason,
      timeRangeRetrying,
      onTimeRangeReasonRetry,
      withTimeRangeAlert,
    ],
  );

  const standaloneChartBody = useMemo(() => renderChart(), [renderChart]);

  const [queryFormData, setQueryFormData] = useState(chart.latestQueryFormData);

  useEffect(() => {
    // only update when `latestQueryFormData` changes AND `triggerRender`
    // is false. No update should be done when only `triggerRender` changes,
    // as this can trigger a query downstream based on incomplete form data.
    // (`latestQueryFormData` is only updated when a a valid request has been
    // triggered). A query that was just started always counts: `triggerRender`
    // is still true then if the last changed control only affects the display.
    if (!triggerRender || chart.chartStatus === 'loading') {
      setQueryFormData(chart.latestQueryFormData);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chart.latestQueryFormData]);

  const elementStyle = useCallback(
    (
      dimension: 'width' | 'height',
      elementSize: number,
      gutterSize: number,
    ) => ({
      [dimension]: `calc(${elementSize}% - ${gutterSize + gutterMargin}px)`,
    }),
    [gutterMargin],
  );

  if (standalone === ExploreStandaloneMode.HideNav) {
    // dom manipulation hack to get rid of the bootstrap theme's body background
    const standaloneClass = 'background-transparent';
    const bodyClasses = document.body.className.split(' ');
    if (!bodyClasses.includes(standaloneClass)) {
      document.body.className += ` ${standaloneClass}`;
    }
    return (
      <div
        id="app"
        data-test="standalone-app"
        css={css`
          position: relative;
          height: 100%;
        `}
      >
        {showDownload && canDownload && (
          <StandaloneDownloadControl
            latestQueryFormData={chart.latestQueryFormData}
            canDownload={canDownload}
            slice={slice}
            ownState={mergedOwnState}
          />
        )}

        {withTimeRangeAlert(standaloneChartBody)}
      </div>
    );
  }

  return (
    <Styles className="chart-container" showSplite={showSplite}>
      <Split
        sizes={splitSizes}
        minSize={MIN_SIZES}
        direction="vertical"
        gutterSize={gutterHeight}
        onDragEnd={onDragEnd}
        elementStyle={elementStyle}
        expandToMin
      >
        {panelBody}
        <DataTablesPane
          ownState={mergedOwnState}
          queryFormData={queryFormData}
          datasource={datasource}
          queryForce={Boolean(force)}
          onCollapseChange={onCollapseChange}
          chartStatus={chart.chartStatus}
          errorMessage={errorMessage}
          setForceQuery={actions.setForceQuery}
          canDownload={canDownload}
          queriesResponse={chart.queriesResponse}
          dashboardId={samplesDashboardId}
        />
      </Split>
    </Styles>
  );
};

export default ExploreChartPanel;
