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
import { ErrorInfo, useCallback, useEffect, useRef } from 'react';
import { t } from '@apache-superset/core/translation';
import { logging } from '@apache-superset/core/utils';
import {
  ensureIsArray,
  FeatureFlag,
  getChartMetadataRegistry,
  isFeatureEnabled,
  QueryFormData,
  SqlaFormData,
  ClientErrorObject,
  DataRecordFilters,
  type FilterState,
  type JsonObject,
  type AgGridChartState,
} from '@superset-ui/core';
import { css, styled } from '@apache-superset/core/theme';
import type { ChartState, Datasource, ChartStatus } from 'src/explore/types';
import { PLACEHOLDER_DATASOURCE } from 'src/dashboard/constants';
import { EmptyState, Loading } from '@superset-ui/core/components';
import { ErrorBoundary } from 'src/components';
import { Logger, LOG_ACTIONS_RENDER_CHART } from 'src/logger/LogUtils';
import { URL_PARAMS } from 'src/constants';
import { getUrlParam } from 'src/utils/urlUtils';
import { isCurrentUserBot } from 'src/utils/isBot';
import type { AsyncModeOverride } from 'src/utils/asyncMode';
import { ChartSource } from 'src/types/ChartSource';
import { ResourceStatus } from 'src/hooks/apiResources/apiResources';
import { Dispatch } from 'redux';
import ChartRenderer, { hasValidPreviousData } from './ChartRenderer';
import { ChartErrorMessage } from './ChartErrorMessage';
import { getChartRequiredFieldsMissingMessage } from '../../utils/getChartRequiredFieldsMissingMessage';

export type ChartErrorType = Partial<ClientErrorObject>;
export interface ChartProps {
  annotationData?: JsonObject;
  actions: Actions;
  chartId: number;
  datasource?: Datasource;
  dashboardId?: number;
  initialValues?: DataRecordFilters;
  formData: QueryFormData;
  labelColors?: string;
  sharedLabelColors?: string;
  width: number;
  height: number;
  setControlValue?: (name: string, value: unknown) => void;
  timeout?: number;
  vizType: string;
  /** Name of the chart, used as the accessible name of its region */
  sliceName?: string;
  triggerRender?: boolean;
  force?: boolean;
  isFiltersInitialized?: boolean;
  chartAlert?: string;
  chartStatus?: ChartStatus;
  chartStackTrace?: string;
  queriesResponse?: ChartState['queriesResponse'];
  latestQueryFormData?: ChartState['latestQueryFormData'];
  triggerQuery?: boolean;
  chartIsStale?: boolean;
  errorMessage?: React.ReactNode;
  addFilter?: (
    col: string,
    vals: unknown[],
    merge?: boolean,
    refresh?: boolean,
  ) => void;
  onQuery?: () => void;
  onFilterMenuOpen?: (chartId: number, column: string) => void;
  onFilterMenuClose?: (chartId: number, column: string) => void;
  ownState?: JsonObject;
  postTransformProps?: (props: JsonObject) => JsonObject;
  datasetsStatus?: 'loading' | 'error' | 'complete';
  isInView?: boolean;
  emitCrossFilters?: boolean;
  /** False when the chart's cross-filter scope reaches no other chart */
  hasCrossFilterTargets?: boolean;
  onChartStateChange?: (chartState: AgGridChartState) => void;
  /** Whether to suppress the loading spinner (during auto-refresh) */
  suppressLoadingSpinner?: boolean;
  filterState?: FilterState;
  /** Per-dashboard `async_mode` override, threaded to self-contained charts. */
  asyncModeOverride?: AsyncModeOverride;
  /** A viewer cannot see some filters that narrow this chart. */
  hasHiddenFilters?: boolean;
}

export type Actions = {
  logEvent(
    LOG_ACTIONS_RENDER_CHART: string,
    arg1: {
      slice_id: number;
      has_err: boolean;
      error_details: string;
      start_offset: number;
      ts: number;
      duration: number;
    },
  ): Dispatch;
  chartRenderingFailed(
    arg0: string,
    chartId: number,
    arg2: string | null,
  ): Dispatch;
  chartRenderingSucceeded(chartId: number): Dispatch;
  postChartFormData(
    formData: SqlaFormData,
    arg1: boolean,
    timeout: number | undefined,
    chartId: number,
    dashboardId: number | undefined,
    ownState: JsonObject | undefined,
  ): Dispatch;
};
const BLANK = {};
const NONEXISTENT_DATASET = t(
  'The dataset associated with this chart no longer exists',
);

const Styles = styled.section<{ height: number; width?: number }>`
  min-height: ${p => p.height}px;
  position: relative;

  .chart-tooltip {
    opacity: 0.75;
    font-size: ${({ theme }) => theme.fontSizeSM}px;
  }

  .slice_container {
    display: flex;
    flex-direction: column;
    justify-content: center;

    height: ${p => p.height}px;

    .pivot_table tbody tr {
      font-feature-settings: 'tnum' 1;
    }

    .alert {
      margin: ${({ theme }) => theme.sizeUnit * 2}px;
    }
  }
`;

const LoadingDiv = styled.div`
  position: absolute;
  left: 50%;
  top: 50%;
  width: 80%;
  transform: translate(-50%, -50%);
`;

const ErrorContainer = styled.div<{ height: number }>`
  height: ${p => p.height}px;
  overflow: auto;
`;

const MessageSpan = styled.span`
  display: block;
  text-align: center;
  margin: ${({ theme }) => theme.sizeUnit * 4}px auto;
  width: fit-content;
  color: ${({ theme }) => theme.colorText};
`;

function Chart({
  addFilter = () => BLANK,
  onFilterMenuOpen = () => BLANK,
  onFilterMenuClose = () => BLANK,
  initialValues = BLANK,
  setControlValue = () => BLANK,
  triggerRender = false,
  dashboardId,
  chartStackTrace,
  force = false,
  isInView = true,
  ...restProps
}: ChartProps): JSX.Element {
  const {
    actions,
    chartId,
    datasource,
    formData,
    timeout,
    ownState,
    chartAlert,
    chartStatus,
    queriesResponse = [],
    errorMessage,
    chartIsStale,
    width,
    height,
    datasetsStatus,
    onQuery,
    annotationData,
    vizType,
    sliceName,
    latestQueryFormData,
    triggerQuery,
    postTransformProps,
    emitCrossFilters,
    hasCrossFilterTargets,
    onChartStateChange,
    suppressLoadingSpinner,
    filterState,
    asyncModeOverride,
    hasHiddenFilters,
  } = restProps;

  const renderStartTimeRef = useRef<number>(Logger.getTimestamp());
  // Update on each render to accurately track render duration
  renderStartTimeRef.current = Logger.getTimestamp();

  // The form data the response in the store was queried with. A filter change
  // updates formData as soon as the new query starts, so a chart kept on screen
  // draws the previous response with its own form data until the new one
  // lands. This lives here rather than in ChartRenderer, which unmounts while a
  // virtualized chart is out of view. A chart mounted while its query is
  // already in flight can't tell which form data that response belongs to.
  // A response that failed to render keeps no form data either: drawn again
  // while the retry is in flight, it would fail the same way.
  //
  // The store records the form data of the request that produced the response
  // as latestQueryFormData. That can lag behind formData: with deferred data,
  // a filter change moves formData on while the chart is off screen, and the
  // response of the request already in flight lands against the newer form
  // data. Charts rendered outside the store have no latestQueryFormData.
  const queriedFormData =
    latestQueryFormData && Object.keys(latestQueryFormData).length > 0
      ? (latestQueryFormData as QueryFormData)
      : formData;
  const responseFormDataRef = useRef<{
    queriesResponse: typeof queriesResponse;
    formData: QueryFormData | undefined;
  }>({
    queriesResponse,
    formData: chartStatus === 'loading' ? undefined : queriedFormData,
  });
  if (responseFormDataRef.current.queriesResponse !== queriesResponse) {
    responseFormDataRef.current = {
      queriesResponse,
      formData: queriedFormData,
    };
  }
  if (chartStatus === 'failed') {
    responseFormDataRef.current.formData = undefined;
  }
  const responseFormData = responseFormDataRef.current.formData;

  const shouldRenderChart = useCallback(
    () =>
      isInView ||
      !isFeatureEnabled(FeatureFlag.DashboardVirtualization) ||
      isCurrentUserBot(),
    [isInView],
  );

  const runQuery = useCallback(() => {
    if (
      isFeatureEnabled(FeatureFlag.DashboardVirtualizationDeferData) &&
      !shouldRenderChart()
    ) {
      return;
    }
    // Create chart with POST request
    actions.postChartFormData(
      formData,
      Boolean(force || getUrlParam(URL_PARAMS.force)), // allow override via url params force=true
      timeout,
      chartId,
      dashboardId,
      ownState,
    );
  }, [
    actions,
    chartId,
    dashboardId,
    formData,
    force,
    ownState,
    shouldRenderChart,
    timeout,
  ]);

  const handleRenderContainerFailure = useCallback(
    (error: Error, info: ErrorInfo) => {
      logging.warn(error);
      actions.chartRenderingFailed(
        error.toString(),
        chartId,
        info?.componentStack ?? null,
      );

      actions.logEvent(LOG_ACTIONS_RENDER_CHART, {
        slice_id: chartId,
        has_err: true,
        error_details: error.toString(),
        start_offset: renderStartTimeRef.current,
        ts: new Date().getTime(),
        duration: Logger.getTimestamp() - renderStartTimeRef.current,
      });
    },
    [actions, chartId],
  );

  // componentDidMount and componentDidUpdate combined
  useEffect(() => {
    if (triggerQuery) {
      runQuery();
    }
  }, [triggerQuery, runQuery]);

  const isAwaitingDatasource = useCallback(
    (queryResponse: ChartErrorType) =>
      !queryResponse?.errors?.[0] &&
      !queryResponse?.message &&
      chartAlert !== undefined &&
      chartAlert !== NONEXISTENT_DATASET &&
      datasource === PLACEHOLDER_DATASOURCE &&
      datasetsStatus !== ResourceStatus.Error,
    [chartAlert, datasetsStatus, datasource],
  );

  const renderErrorMessage = useCallback(
    (queryResponse: ChartErrorType) => {
      const error = queryResponse?.errors?.[0];
      const message = queryResponse?.message || chartAlert;

      // if datasource is still loading, don't render JS errors
      // but always show backend API errors (structured or message-only)
      // so users can see real issues like auth failures
      if (isAwaitingDatasource(queryResponse)) {
        return (
          <Styles
            key={chartId}
            data-ui-anchor="chart"
            className="chart-container"
            data-test="chart-container"
            height={height}
          >
            <Loading size={dashboardId ? 's' : 'm'} muted={!!dashboardId} />
          </Styles>
        );
      }

      return (
        <ChartErrorMessage
          key={chartId}
          chartId={chartId}
          error={error}
          subtitle={message}
          link={queryResponse ? queryResponse.link : undefined}
          source={dashboardId ? ChartSource.Dashboard : ChartSource.Explore}
          stackTrace={chartStackTrace}
        />
      );
    },
    [
      chartAlert,
      chartId,
      chartStackTrace,
      dashboardId,
      height,
      isAwaitingDatasource,
    ],
  );

  const renderSpinner = useCallback(
    (databaseName: string | undefined) => {
      const message = databaseName
        ? t('Waiting on %s', databaseName)
        : t('Waiting on database...');

      return (
        <LoadingDiv>
          <Loading
            position="inline-centered"
            size={dashboardId ? 's' : 'm'}
            muted={!!dashboardId}
          />
          <MessageSpan>{message}</MessageSpan>
        </LoadingDiv>
      );
    },
    [dashboardId],
  );

  const renderChartContainer = useCallback(
    () => (
      <div className="slice_container" data-test="slice-container">
        {shouldRenderChart() ? (
          <ChartRenderer
            annotationData={annotationData}
            actions={actions}
            chartId={chartId}
            datasource={datasource}
            initialValues={initialValues}
            formData={formData}
            height={height}
            width={width}
            setControlValue={setControlValue}
            vizType={vizType}
            triggerRender={triggerRender}
            chartAlert={chartAlert}
            chartStatus={chartStatus}
            queriesResponse={queriesResponse}
            responseFormData={responseFormData}
            triggerQuery={triggerQuery}
            chartIsStale={chartIsStale}
            addFilter={addFilter}
            onFilterMenuOpen={onFilterMenuOpen}
            onFilterMenuClose={onFilterMenuClose}
            ownState={ownState}
            postTransformProps={postTransformProps}
            emitCrossFilters={emitCrossFilters}
            hasCrossFilterTargets={hasCrossFilterTargets}
            onChartStateChange={onChartStateChange}
            latestQueryFormData={latestQueryFormData}
            filterState={filterState}
            suppressLoadingSpinner={suppressLoadingSpinner}
            source={dashboardId ? ChartSource.Dashboard : ChartSource.Explore}
            asyncModeOverride={asyncModeOverride}
            hasHiddenFilters={hasHiddenFilters}
          />
        ) : (
          <Loading size={dashboardId ? 's' : 'm'} muted={!!dashboardId} />
        )}
      </div>
    ),
    [
      actions,
      addFilter,
      annotationData,
      asyncModeOverride,
      hasHiddenFilters,
      chartAlert,
      chartId,
      chartIsStale,
      chartStatus,
      dashboardId,
      datasource,
      emitCrossFilters,
      filterState,
      formData,
      hasCrossFilterTargets,
      height,
      initialValues,
      latestQueryFormData,
      onChartStateChange,
      onFilterMenuClose,
      onFilterMenuOpen,
      ownState,
      postTransformProps,
      queriesResponse,
      responseFormData,
      setControlValue,
      shouldRenderChart,
      suppressLoadingSpinner,
      triggerQuery,
      triggerRender,
      vizType,
      width,
    ],
  );

  const databaseName =
    datasource?.parent?.name ??
    (datasource?.database?.name as string | undefined);

  const isLoading = chartStatus === 'loading';
  const canDrawPreviousResponse =
    responseFormData !== undefined &&
    hasValidPreviousData(
      queriesResponse,
      responseFormData,
      formData.viz_type || vizType,
    );
  // Suppress spinner during auto-refresh to avoid visual flicker. A chart that
  // can't draw its previous response (a Matrixify grid, or one that failed to
  // render) would leave an empty box until the new one lands, so it keeps it.
  const showSpinner =
    isLoading && (!suppressLoadingSpinner || !canDrawPreviousResponse);
  // A dashboard chart with a previous response stays on screen while it
  // refreshes, and the spinner is drawn over it instead of replacing it.
  // A chart that fetches its own data (deck.gl Multiple Layers) only starts
  // reloading it once its own query lands and the spinner is gone, so kept on
  // screen it would show the previous data with no sign of the reload. It gets
  // the regular spinner and loads its data again when it mounts.
  const chartFetchesOwnData =
    getChartMetadataRegistry().get(formData.viz_type || vizType)
      ?.enableNoResults === false;
  const keepChartOnScreen =
    isLoading &&
    !!dashboardId &&
    !chartFetchesOwnData &&
    canDrawPreviousResponse;
  // Accessible name of the chart region: the chart's name when the caller
  // supplies it, otherwise the name of its chart type (unsaved charts).
  const chartLabel =
    sliceName ||
    getChartMetadataRegistry().get(formData.viz_type || vizType)?.name ||
    formData.viz_type ||
    vizType;

  if (datasource?.metadata_error) {
    return (
      <ErrorContainer className="chart-container" height={height}>
        {renderErrorMessage({ message: datasource.metadata_error })}
      </ErrorContainer>
    );
  }

  if (chartStatus === 'failed') {
    const failedResponses = (
      queriesResponse?.length ? queriesResponse : [{}]
    ) as ChartErrorType[];
    return (
      <ErrorContainer
        className={
          failedResponses.some(item => isAwaitingDatasource(item))
            ? undefined
            : 'chart-container'
        }
        height={height}
      >
        {failedResponses.map(item => renderErrorMessage(item))}
      </ErrorContainer>
    );
  }

  if (chartStatus === 'stopped') {
    return (
      <EmptyState
        size="large"
        title={chartAlert || t('Updating chart was stopped')}
        description={
          <span>
            {t('Run a new query using the "Update chart" button or')}{' '}
            <button
              type="button"
              onClick={onQuery}
              css={css`
                appearance: none;
                border: none;
                background: none;
                padding: 0;
                font: inherit;
                cursor: pointer;
                text-decoration: underline;
              `}
            >
              {t('click here')}
            </button>
            .
          </span>
        }
        image="chart.svg"
      />
    );
  }

  if (errorMessage && ensureIsArray(queriesResponse).length === 0) {
    return (
      <EmptyState
        size="large"
        title={t('Add required control values to preview chart')}
        description={getChartRequiredFieldsMissingMessage(true)}
        image="chart.svg"
      />
    );
  }
  if (
    !isLoading &&
    !chartAlert &&
    !errorMessage &&
    chartIsStale &&
    ensureIsArray(queriesResponse).length === 0
  ) {
    return (
      <EmptyState
        size="large"
        title={t('Your chart is ready to go!')}
        description={
          <span>
            {t(
              'Click on "Create chart" button in the control panel on the left to preview a visualization or',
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
                cursor: pointer;
                text-decoration: underline;
              `}
            >
              {t('click here')}
            </button>
            .
          </span>
        }
        image="chart.svg"
      />
    );
  }

  return (
    <ErrorBoundary onError={handleRenderContainerFailure} showMessage={false}>
      <Styles
        data-ui-anchor="chart"
        className="chart-container"
        data-test="chart-container"
        height={height}
        width={width}
        aria-label={chartLabel}
      >
        {showSpinner && !keepChartOnScreen
          ? renderSpinner(databaseName)
          : renderChartContainer()}
        {showSpinner && keepChartOnScreen && <Loading size="s" muted />}
      </Styles>
    </ErrorBoundary>
  );
}
export default Chart;
