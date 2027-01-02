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
import cx from 'classnames';
import {
  isDownloadReasonRequired,
  requestDownloadReason,
} from 'src/utils/downloadReason';
import { useAppSelector } from 'src/views/store';
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useMemo,
  useState,
  useContext,
  memo,
  RefObject,
} from 'react';
import type {
  ChartCustomization,
  JsonObject,
  QueryFormData,
} from '@superset-ui/core';
import { DatasourceType, parseResponse, VizType } from '@superset-ui/core';
import { styled } from '@apache-superset/core/theme';
import { t } from '@apache-superset/core/translation';
import { Loading } from '@superset-ui/core/components';
import { debounce, kebabCase } from 'lodash-es';
import { bindActionCreators } from 'redux';
import { shallowEqual, useDispatch, useSelector } from 'react-redux';
import { selectChartDatasources } from 'src/dashboard/util/charts/getIgnoredDashboardFilterIds';

import { exportChart } from 'src/explore/exploreUtils';
import ChartContainer from 'src/components/Chart/ChartContainer';
import LastQueriedLabel from 'src/components/LastQueriedLabel';
import {
  StreamingExportModal,
  useStreamingExport,
} from 'src/components/StreamingExportModal';
import {
  LOG_ACTIONS_CHANGE_DASHBOARD_FILTER,
  LOG_ACTIONS_EXPLORE_DASHBOARD_CHART,
  LOG_ACTIONS_CHART_DOWNLOAD_AS_PDF,
  LOG_ACTIONS_EXPORT_CSV_DASHBOARD_CHART,
  LOG_ACTIONS_EXPORT_XLSX_DASHBOARD_CHART,
  LOG_ACTIONS_FORCE_REFRESH_CHART,
} from 'src/logger/LogUtils';
import { DEFAULT_CSV_STREAMING_ROW_THRESHOLD } from 'src/constants';
import { enforceSharedLabelsColorsArray } from 'src/utils/colorScheme';
import exportPivotExcel from 'src/utils/downloadAsPivotExcel';
import { truncationWarning } from 'src/utils/preparePdfCapture';
import { buildTablePdfWithin, canDrawInPdf } from 'src/utils/tableToPdf';
import tablePdfFromData, {
  type TableQueryResult,
} from 'src/utils/tablePdfFromData';
import type { RootState, Datasource, Slice } from 'src/dashboard/types';
import { withChartDisplayLabels } from 'src/dashboard/util/withChartDisplayLabels';
import { selectHasCrossFilterTargets } from 'src/dashboard/util/crossFilters';
import {
  convertChartStateToOwnState,
  hasChartStateConverter,
} from '../../../util/chartStateConverter';
import { useIsChartAutoRefreshing } from 'src/dashboard/contexts/AutoRefreshContext';

import SliceHeader from '../../SliceHeader';
import MissingChart from '../../MissingChart';

import {
  addDangerToast,
  addInfoToast,
  addSuccessToast,
  addWarningToast,
  removeToast,
} from '../../../../components/MessageToasts/actions';
import { isTreeQueryMode } from '@superset-ui/plugin-chart-ag-grid-table';
import {
  setFocusedFilterField,
  toggleExpandSlice,
  unsetFocusedFilterField,
  updateChartState,
} from '../../../actions/dashboardState';
import { changeFilter } from '../../../actions/dashboardFilters';
import { refreshChart } from '../../../../components/Chart/chartAction';
import { logEvent } from '../../../../logger/actions';
import {
  getActiveFilters,
  getAppliedFilterValues,
} from '../../../util/activeDashboardFilters';
import getFormDataWithExtraFilters from '../../../util/charts/getFormDataWithExtraFilters';
import { useChartCustomizationFromRedux } from '../../nativeFilters/state';
import { PLACEHOLDER_DATASOURCE } from '../../../constants';
import { DashboardDatasetsContext } from '../../../contexts/DashboardDatasetsContext';
import useChartTimeRangeHold from './useChartTimeRangeHold';
import HeldChartPlaceholder from './HeldChartPlaceholder';

interface ChartProps {
  id: number;
  componentId: string;
  dashboardId: number;
  width: number;
  height: number;
  updateSliceName: (sliceId: number, name: string) => void;
  isComponentVisible?: boolean;
  handleToggleFullSize: () => void;
  setControlValue?: (controlName: string, value: unknown) => void;
  sliceName: string;
  isFullSize?: boolean;
  extraControls?: JsonObject;
  isInView?: boolean;
  cacheBusterProp?: string | number;
  chartHolderRef?: RefObject<HTMLDivElement>;
}

const RESIZE_TIMEOUT = 500;
const DEFAULT_HEADER_HEIGHT = 22;
const QUERIED_LABEL_HEIGHT = 24;

const ChartWrapper = styled.div`
  overflow: hidden;
  position: relative;

  &.dashboard-chart--overflowable {
    overflow: visible;
  }
`;

const ChartOverlay = styled.div`
  position: absolute;
  top: 0;
  left: 0;
  z-index: 5;
`;

const SliceContainer = styled.div`
  display: flex;
  flex-direction: column;
  max-height: 100%;
`;

const EMPTY_OBJECT: Record<string, never> = {};

// Stable no-op fallback for optional callbacks so we don't allocate a new
// function on every render (keeps referential equality for memoized children).
const NOOP = () => {};

// Helper function to get chart state with fallback
const getChartStateWithFallback = (
  chartState: { state?: JsonObject } | undefined,
  formData: JsonObject,
  vizType: string,
): JsonObject | null => {
  if (!hasChartStateConverter(vizType)) {
    return null;
  }

  return (
    chartState?.state || formData.table_state || formData.pivot_table_state
  );
};

// Helper function to create own state with chart state conversion
const createOwnStateWithChartState = (
  baseOwnState: JsonObject,
  chartState: { state?: JsonObject } | undefined,
  vizType: string,
): JsonObject => {
  const state = getChartStateWithFallback(chartState, {}, vizType);

  if (!state) {
    return baseOwnState;
  }

  const convertedState = convertChartStateToOwnState(vizType, state);
  return {
    ...baseOwnState,
    ...convertedState,
    chartState: state,
  };
};

const Chart = (props: ChartProps) => {
  const currentDashboardDatasets = useContext(DashboardDatasetsContext);
  const dispatch = useDispatch();
  const descriptionRef = useRef<HTMLElement>(null);
  const headerRef = useRef<HTMLDivElement>(null);

  const boundActionCreators = useMemo(
    () =>
      bindActionCreators(
        {
          addSuccessToast,
          addDangerToast,
          addWarningToast,
          addInfoToast,
          removeToast,
          toggleExpandSlice,
          changeFilter,
          setFocusedFilterField,
          unsetFocusedFilterField,
          refreshChart,
          logEvent,
        },
        dispatch,
      ),
    [dispatch],
  );

  const chart = useSelector((state: RootState) => state.charts[props.id]);
  const sourceDatasources = useAppSelector(
    selectChartDatasources,
    shallowEqual,
  );
  const queriesResponse = chart?.queriesResponse;
  const chartUpdateEndTime = chart?.chartUpdateEndTime;
  const chartStatus = chart?.chartStatus;
  const annotationQuery = chart?.annotationQuery;

  const slice: Slice | Record<string, never> = useSelector(
    (state: RootState) => state.sliceEntities.slices[props.id] || EMPTY_OBJECT,
  );
  const sliceVizType = slice.viz_type;
  const sliceSliceId = slice.slice_id;
  const sliceSliceName = slice.slice_name;
  const editMode = useSelector(
    (state: RootState) => state.dashboardState.editMode,
  );
  const isExpanded = useSelector(
    (state: RootState) =>
      !!(
        state.dashboardState.expandedSlices?.[props.id] ??
        state.dashboardState.expandAllSlices
      ),
  );
  const supersetCanExplore = useSelector(
    (state: RootState) =>
      !!(state.dashboardInfo as JsonObject).superset_can_explore,
  );
  const supersetCanShare = useSelector(
    (state: RootState) =>
      !!(state.dashboardInfo as JsonObject).superset_can_share,
  );
  const supersetCanDownload = useSelector(
    (state: RootState) =>
      !!(state.dashboardInfo as JsonObject).superset_can_download,
  );
  const timeout: number = useSelector(
    (state: RootState) =>
      state.dashboardInfo.common.conf.SUPERSET_WEBSERVER_TIMEOUT as number,
  );
  const emitCrossFilters = useSelector(
    (state: RootState) => !!state.dashboardInfo.crossFiltersEnabled,
  );
  const hasCrossFilterTargets = useSelector((state: RootState) =>
    selectHasCrossFilterTargets(state, props.id),
  );
  const maxRows: number = useSelector(
    (state: RootState) => state.dashboardInfo.common.conf.SQL_MAX_ROW as number,
  );
  const streamingThreshold: number = useSelector(
    (state: RootState) =>
      (state.dashboardInfo.common.conf.CSV_STREAMING_ROW_THRESHOLD as number) ||
      DEFAULT_CSV_STREAMING_ROW_THRESHOLD,
  );
  const pdfMaxRows: number = useSelector(
    (state: RootState) =>
      (state.dashboardInfo.common.conf.TABLE_PDF_EXPORT_MAX_ROWS as number) ||
      10000,
  );
  const pdfMaxPages: number = useSelector(
    (state: RootState) =>
      (state.dashboardInfo.common.conf.TABLE_PDF_EXPORT_MAX_PAGES as number) ||
      500,
  );
  const pdfMaxMb: number = useSelector(
    (state: RootState) =>
      (state.dashboardInfo.common.conf.TABLE_PDF_EXPORT_MAX_MB as number) || 25,
  );
  const datasource: Datasource = useSelector(
    (state: RootState) =>
      (chart?.form_data?.datasource &&
        state.datasources[chart.form_data.datasource]) ||
      PLACEHOLDER_DATASOURCE,
  );
  const chartDatasource = useMemo(
    () => withChartDisplayLabels(datasource, props.id),
    [datasource, props.id],
  );
  const dashboardInfo = useSelector((state: RootState) => state.dashboardInfo);
  const showChartTimestamps: boolean = useSelector(
    (state: RootState) =>
      (state.dashboardInfo?.metadata as JsonObject)?.show_chart_timestamps ??
      false,
  );
  const suppressLoadingSpinner = useIsChartAutoRefreshing(props.id);

  const isCached: boolean[] = useMemo(
    () =>
      queriesResponse?.map(
        // eslint-disable-next-line camelcase
        (q: JsonObject) => q.is_cached as boolean,
      ) || [],
    [queriesResponse],
  );

  const [descriptionHeight, setDescriptionHeight] = useState(0);
  const [height, setHeight] = useState(props.height);
  const [width, setWidth] = useState(props.width);

  const [isStreamingModalVisible, setIsStreamingModalVisible] = useState(false);
  const { progress, startExport, cancelExport, resetExport, retryExport } =
    useStreamingExport({
      onComplete: () => {
        // Don't show toast here - wait for user to click Download button
      },
      onError: () => {
        boundActionCreators.addDangerToast(
          t('Export failed - please try again'),
        );
      },
    });

  // a streamed export warns about the row limit only once its file is saved
  const streamingLimitWarning = useRef<string>();
  const addLimitWarning = useCallback(
    (warning?: string) => {
      if (warning) {
        boundActionCreators.addWarningToast(warning, { duration: 15000 });
      }
    },
    [boundActionCreators.addWarningToast],
  );

  const handleDownloadComplete = useCallback(() => {
    boundActionCreators.addSuccessToast(t('CSV file downloaded successfully'));
    addLimitWarning(streamingLimitWarning.current);
  }, [boundActionCreators, addLimitWarning]);
  // eslint-disable-next-line react-hooks/exhaustive-deps, react-hooks/use-memo
  const resize = useCallback(
    debounce(() => {
      const { width, height } = props;
      setHeight(height);
      setWidth(width);
    }, RESIZE_TIMEOUT),
    [props.width, props.height],
  );

  const ownColorScheme = chart?.form_data?.color_scheme as string | undefined;

  const addFilter = useCallback(
    (col: string, vals: unknown[], merge = true, _refresh = true) => {
      boundActionCreators.logEvent(LOG_ACTIONS_CHANGE_DASHBOARD_FILTER, {
        id: chart?.id,
        columns: vals !== null ? [col] : [],
      });
      boundActionCreators.changeFilter(chart?.id, { [col]: vals }, merge);
    },
    [boundActionCreators.logEvent, boundActionCreators.changeFilter, chart?.id],
  );

  // Chart state handler for stateful charts
  const handleChartStateChange = useCallback(
    (chartStateArg: JsonObject) => {
      if (hasChartStateConverter(sliceVizType)) {
        dispatch(
          updateChartState(
            props.id,
            sliceVizType,
            chartStateArg as unknown as import('@superset-ui/core').AgGridChartState,
          ),
        );
      }
    },
    [dispatch, props.id, sliceVizType],
  );

  useLayoutEffect(() => {
    if (!isExpanded || !descriptionRef.current) {
      setDescriptionHeight(0);
      return undefined;
    }

    let isDescriptionHeightSet = false;
    const initialHeight = descriptionRef.current.offsetHeight;
    if (initialHeight > 0) {
      setDescriptionHeight(initialHeight);
      isDescriptionHeightSet = true;
    }

    if (typeof ResizeObserver !== 'undefined') {
      const observer = new ResizeObserver(entries => {
        for (const entry of entries) {
          if (entry.target === descriptionRef.current) {
            const height = (entry.target as HTMLElement).offsetHeight;
            if (height > 0 || !isDescriptionHeightSet) {
              setDescriptionHeight(height);
              isDescriptionHeightSet = true;
            }
          }
        }
      });

      observer.observe(descriptionRef.current);

      return () => {
        observer.disconnect();
      };
    }

    return undefined;
  }, [isExpanded]);

  useEffect(
    () => () => {
      resize.cancel();
    },
    [resize],
  );

  useEffect(() => {
    resize();
  }, [resize, props.isFullSize]);

  const getHeaderHeight = useCallback((): number => {
    if (headerRef.current) {
      const computedMarginBottom = getComputedStyle(
        headerRef.current,
      ).getPropertyValue('margin-bottom');
      const marginBottom = parseInt(computedMarginBottom, 10) || 0;
      const computedHeight = getComputedStyle(
        headerRef.current,
      ).getPropertyValue('height');
      const headerHeight =
        parseInt(computedHeight, 10) || DEFAULT_HEADER_HEIGHT;
      return headerHeight + marginBottom;
    }
    return DEFAULT_HEADER_HEIGHT;
  }, [headerRef]);

  const queriedDttm: string | null = Array.isArray(queriesResponse)
    ? (((queriesResponse[queriesResponse.length - 1] as JsonObject)
        ?.queried_dttm as string | null) ?? null)
    : null;

  const getChartHeight = useCallback((): number => {
    const headerHeight = getHeaderHeight();
    const queriedLabelHeight =
      showChartTimestamps && queriedDttm != null ? QUERIED_LABEL_HEIGHT : 0;
    return Math.max(
      height - headerHeight - descriptionHeight - queriedLabelHeight,
      20,
    );
  }, [
    getHeaderHeight,
    height,
    descriptionHeight,
    queriedDttm,
    showChartTimestamps,
  ]);

  const handleFilterMenuOpen = useCallback(
    (chartId: number, column: string) => {
      boundActionCreators.setFocusedFilterField(chartId, column);
    },
    [boundActionCreators.setFocusedFilterField],
  );

  const handleFilterMenuClose = useCallback(
    (chartId: number, column: string) => {
      boundActionCreators.unsetFocusedFilterField(chartId, column);
    },
    [boundActionCreators.unsetFocusedFilterField],
  );

  const logExploreChart = useCallback(() => {
    boundActionCreators.logEvent(LOG_ACTIONS_EXPLORE_DASHBOARD_CHART, {
      slice_id: sliceSliceId,
      is_cached: isCached,
    });
  }, [boundActionCreators.logEvent, sliceSliceId, isCached]);

  const chartConfiguration = useSelector(
    (state: RootState) => state.dashboardInfo.metadata?.chart_configuration,
  );
  const chartCustomizationItems = useChartCustomizationFromRedux();
  const colorScheme = useSelector(
    (state: RootState) => state.dashboardState.colorScheme,
  );
  const colorNamespace = useSelector(
    (state: RootState) =>
      (state.dashboardState as JsonObject).colorNamespace as string | undefined,
  );
  const datasetsStatus = useSelector(
    (state: RootState) =>
      (state.dashboardState as JsonObject).datasetsStatus as string | undefined,
  );
  const allSliceIds = useSelector(
    (state: RootState) => state.dashboardState.sliceIds,
  );
  const nativeFilters = useSelector(
    (state: RootState) => state.nativeFilters?.filters,
  );
  const dataMask = useSelector((state: RootState) => state.dataMask);
  const dataMaskOwnState = dataMask[props.id]?.ownState;
  const chartState = useSelector(
    (state: RootState) => state.dashboardState.chartStates?.[props.id],
  );
  const labelsColor: JsonObject = useSelector(
    (state: RootState) =>
      state.dashboardInfo?.metadata?.label_colors || EMPTY_OBJECT,
  );
  const labelsColorMap: JsonObject = useSelector(
    (state: RootState) =>
      state.dashboardInfo?.metadata?.map_label_colors || EMPTY_OBJECT,
  );
  const sharedLabelsColors = useSelector((state: RootState) =>
    enforceSharedLabelsColorsArray(
      state.dashboardInfo?.metadata?.shared_label_colors,
    ),
  );

  const formData = useMemo(() => {
    const filteredFormData = getFormDataWithExtraFilters({
      sourceDatasources,
      chart: { id: chart?.id ?? props.id, form_data: chart?.form_data }, // avoid passing the whole chart object
      chartConfiguration,
      chartCustomizationItems: chartCustomizationItems as ChartCustomization[],
      filters: getAppliedFilterValues(props.id),
      colorScheme,
      colorNamespace,
      sliceId: props.id,
      nativeFilters,
      allSliceIds,
      dataMask,
      extraControls: (props.extraControls || {}) as Record<
        string,
        string | boolean | null
      >,
      labelsColor,
      labelsColorMap,
      sharedLabelsColors,
      ownColorScheme,
    });
    if (
      (chart?.form_data?.viz_type !== VizType.Table &&
        chart?.form_data?.viz_type !== VizType.TableAgGrid) ||
      !chart.form_data.datasource?.endsWith(`__${DatasourceType.SemanticView}`)
    ) {
      return filteredFormData;
    }

    // Saved dashboard form data may predate the current semantic view schema.
    // Missing metadata is unknown, never proof that an axis is non-temporal.
    const currentDatasource =
      currentDashboardDatasets?.dashboardId === props.dashboardId
        ? currentDashboardDatasets.datasets.find(
            candidate =>
              candidate.uid === chart.form_data.datasource &&
              candidate.type === DatasourceType.SemanticView,
          )
        : undefined;
    const temporalColumnsLookup = currentDatasource
      ? Object.fromEntries(
          (currentDatasource.columns ?? [])
            .filter(column => typeof column.is_dttm === 'boolean')
            .map(column => [column.column_name, column.is_dttm]),
        )
      : undefined;
    return {
      ...filteredFormData,
      temporal_columns_lookup: temporalColumnsLookup,
    };
  }, [
    sourceDatasources,
    chart?.id,
    chart?.form_data,
    chartConfiguration,
    chartCustomizationItems,
    props.id,
    props.extraControls,
    colorScheme,
    colorNamespace,
    nativeFilters,
    allSliceIds,
    dataMask,
    labelsColor,
    labelsColorMap,
    sharedLabelsColors,
    ownColorScheme,
    currentDashboardDatasets,
    props.dashboardId,
  ]);

  // The first query must use the metadata snapshot, not consume its trigger
  // while the lookup needed to classify a saved duration is still loading.
  // Per-source edit-mode fetches and save refreshes have their own lifecycle;
  // a page-level error must not bypass one of those pending requests.
  // Settled failures remain queryable so the backend can report the error.
  const waitingForTemporalMetadata =
    (chart?.form_data?.viz_type === VizType.Table ||
      chart?.form_data?.viz_type === VizType.TableAgGrid) &&
    chart.form_data.datasource?.endsWith(`__${DatasourceType.SemanticView}`) &&
    Boolean(
      formData.extra_form_data?.time_grain_sqla ||
      ('time_grain_sqla' in formData && formData.time_grain_sqla),
    ) &&
    ((dashboardInfo.id === props.dashboardId &&
      Boolean(
        dashboardInfo.semanticDatasetsRequestId ||
        dashboardInfo.semanticDatasetRequests?.[chart.form_data.datasource],
      )) ||
      (datasetsStatus !== 'error' &&
        currentDashboardDatasets?.dashboardId !== props.dashboardId));

  (formData as JsonObject).dashboardId = dashboardInfo.id;

  // Memoize ownState so it keeps a stable reference across re-renders that
  // don't change its logical value. ViewQueryModal depends on ownState; a fresh
  // object on every render would refetch the query unnecessarily.
  const ownState = useMemo(
    () =>
      createOwnStateWithChartState(
        (dataMaskOwnState as JsonObject) || EMPTY_OBJECT,
        {
          state:
            getChartStateWithFallback(
              chartState as { state?: JsonObject } | undefined,
              formData as JsonObject,
              sliceVizType,
            ) ?? undefined,
        },
        sliceVizType,
      ),
    [dataMaskOwnState, chartState, formData, sliceVizType],
  );
  const hold = useChartTimeRangeHold({
    chartId: props.id,
    chart,
    formData: formData as unknown as QueryFormData,
    ownState,
  });

  const pdfProgressId = useRef<string>();
  // the on-screen export, for text the PDF fonts cannot draw
  const pdfFallback = useRef<() => void>();
  // one message at a time, kept up until replaced or cleared
  const showPDFProgress = useCallback(
    (message?: string) => {
      if (pdfProgressId.current) {
        boundActionCreators.removeToast(pdfProgressId.current);
      }
      pdfProgressId.current = message
        ? boundActionCreators.addInfoToast(message, {
            duration: 0,
            loading: true,
          }).payload.id
        : undefined;
    },
    [boundActionCreators.addInfoToast, boundActionCreators.removeToast],
  );

  const pdfRowLimit = Math.min(
    Number((formData as JsonObject).row_limit) || pdfMaxRows,
    pdfMaxRows,
  );

  const saveTablePDF = useCallback(
    async (blob: Blob, filename?: string) => {
      const title = sliceSliceName || 'table';
      // json-bigint keeps the digits of integers too large for a JS number
      const { json } = await parseResponse(
        Promise.resolve(new Response(await blob.text())),
        'json-bigint',
      );
      const results = (json as JsonObject).result as TableQueryResult[];
      const [result] = results;
      showPDFProgress(
        t('Creating the PDF of %s rows…', result.data.length.toLocaleString()),
      );
      // let the message paint before the PDF work takes over the page
      await new Promise(resolve => setTimeout(resolve, 50));
      // as in the chart, the summary query comes last when there is one
      const { show_totals: showTotals, query_mode: queryMode } =
        formData as JsonObject;
      const totals =
        showTotals && queryMode !== 'raw' && results.length > 1
          ? results[results.length - 1].data[0]
          : undefined;
      const table = tablePdfFromData(
        title,
        result,
        formData as JsonObject,
        chartDatasource,
        totals,
      );
      if (!canDrawInPdf(table)) {
        boundActionCreators.addWarningToast(
          t(
            'Some of this text cannot be drawn as PDF text, so this PDF is a picture of the rows on screen.',
          ),
        );
        pdfFallback.current?.();
        return;
      }
      // Only this export's own rows are counted: the dashboard's count can be
      // older. A query that filled a limit below the chart's may have more.
      const totalRows = result.data.length;
      const hasMore =
        totalRows >= pdfRowLimit &&
        Number((formData as JsonObject).row_limit) !== pdfRowLimit;
      const { doc, shownRows, shownColumns } = buildTablePdfWithin(
        table,
        {
          maxPages: pdfMaxPages,
          maxBytes: pdfMaxMb * 1024 * 1024,
        },
        totalRows,
        hasMore,
      );
      doc.save(
        filename || `${kebabCase(title)}-${new Date().toISOString()}.pdf`,
      );
      const columnWarning = truncationWarning(
        null,
        shownColumns < table.headers.length
          ? [shownColumns, table.headers.length]
          : null,
      );
      if (columnWarning) {
        boundActionCreators.addDangerToast(columnWarning);
      }
      if (hasMore || totalRows > shownRows) {
        const limits = [
          pdfRowLimit.toLocaleString(),
          pdfMaxPages.toLocaleString(),
          pdfMaxMb.toLocaleString(),
        ];
        boundActionCreators.addWarningToast(
          hasMore
            ? t(
                'PDF limit reached: it has the first %s rows, and there may be more (limit: %s rows, %s pages or %s MB, whichever is reached first). Narrow the filters, or use CSV export for more.',
                shownRows.toLocaleString(),
                ...limits,
              )
            : t(
                'PDF limit reached: it has the first %s of %s rows (limit: %s rows, %s pages or %s MB, whichever is reached first). Narrow the filters, or use CSV export for more.',
                shownRows.toLocaleString(),
                totalRows.toLocaleString(),
                ...limits,
              ),
          { duration: 15000 },
        );
      }
    },
    [
      sliceSliceName,
      formData,
      chartDatasource,
      boundActionCreators.addDangerToast,
      showPDFProgress,
      pdfRowLimit,
      pdfMaxPages,
      pdfMaxMb,
      boundActionCreators.addWarningToast,
    ],
  );

  const exportTable = useCallback(
    async (
      format: string,
      isFullCSV: boolean,
      isPivot: boolean,
      customFilename?: string,
    ) => {
      // the download menu already logs a PDF export
      if (format !== 'pdf') {
        const logAction =
          format === 'csv'
            ? LOG_ACTIONS_EXPORT_CSV_DASHBOARD_CHART
            : LOG_ACTIONS_EXPORT_XLSX_DASHBOARD_CHART;
        boundActionCreators.logEvent(logAction, {
          slice_id: sliceSliceId,
          is_cached: isCached,
        });
      }

      let exportFormData = isFullCSV
        ? { ...formData, row_limit: maxRows }
        : formData;
      if (format === 'pdf') {
        const chartRowLimit = Number((formData as JsonObject).row_limit) || 0;
        exportFormData = {
          ...formData,
          row_limit: pdfRowLimit,
          // "Row limit" percentages stay shares of the chart's rows
          ...(chartRowLimit !== pdfRowLimit && {
            percent_window_row_limit: chartRowLimit,
          }),
        };
      }
      const resultType = isPivot ? 'post_processed' : 'full';

      let actualRowCount: number | undefined;
      const vizType = (formData as JsonObject)?.viz_type;
      const isTableViz =
        vizType === VizType.Table || vizType === VizType.TableAgGrid;

      if (
        isTableViz &&
        queriesResponse &&
        queriesResponse.length > 1 &&
        (queriesResponse[1] as JsonObject)?.data?.[0]?.rowcount
      ) {
        actualRowCount = (
          (queriesResponse[1] as JsonObject).data as JsonObject[]
        )[0].rowcount as number;
      } else if ((queriesResponse?.[0] as JsonObject)?.sql_rowcount != null) {
        actualRowCount = (queriesResponse![0] as JsonObject)
          .sql_rowcount as number;
      } else if ((queriesResponse?.[0] as JsonObject)?.rowcount != null) {
        actualRowCount = (queriesResponse![0] as JsonObject).rowcount as number;
      } else {
        actualRowCount = (exportFormData as JsonObject)?.row_limit as
          | number
          | undefined;
      }

      const isSemanticView =
        datasource?.type === DatasourceType.SemanticView ||
        (typeof (formData as JsonObject)?.datasource === 'string' &&
          ((formData as JsonObject).datasource as string).endsWith(
            `__${DatasourceType.SemanticView}`,
          ));
      // a CSV or Excel file stops at the chart's row limit without saying so
      const fileKind =
        (format === 'csv' && 'CSV') || (format === 'xlsx' && 'Excel');
      let limitWarning: string | undefined;
      const rowLimit = Number((exportFormData as JsonObject)?.row_limit);
      // a Tree export has a row per child, so its parent count says nothing here
      const isFlatTable =
        isTableViz && !isTreeQueryMode(formData as JsonObject);
      if (fileKind && isFlatTable && !isPivot && rowLimit) {
        const counted = (queriesResponse?.[1] as JsonObject)?.data?.[0];
        // only charts showing total rows know how many there are past the limit
        const total: number | undefined = counted?.total_rowcount;
        const loaded: number =
          counted?.rowcount ??
          (queriesResponse?.[0] as JsonObject)?.rowcount ??
          0;
        if (total === undefined ? loaded >= rowLimit : total > rowLimit) {
          limitWarning =
            total === undefined
              ? t(
                  '%s limit reached: it has the first %s rows, and there may be more. Narrow the filters to get the rest.',
                  fileKind,
                  rowLimit.toLocaleString(),
                )
              : t(
                  '%s limit reached: it has the first %s of %s rows. Narrow the filters to get the rest.',
                  fileKind,
                  rowLimit.toLocaleString(),
                  total.toLocaleString(),
                );
        }
      }

      // Handle streaming CSV exports based on row threshold
      const shouldUseStreaming =
        !isSemanticView &&
        format === 'csv' &&
        !isPivot &&
        actualRowCount !== undefined &&
        actualRowCount >= streamingThreshold;
      let filename = customFilename ? `${customFilename}.${format}` : undefined;
      if (shouldUseStreaming && !filename) {
        const now = new Date();
        const date = now.toISOString().slice(0, 10);
        const time = now.toISOString().slice(11, 19).replace(/:/g, '');
        const timestamp = `_${date}_${time}`;
        const chartName =
          sliceSliceName || (formData as JsonObject).viz_type || 'chart';
        const safeChartName = (chartName as string).replace(
          /[^a-zA-Z0-9_-]/g,
          '_',
        );
        filename = `${safeChartName}${timestamp}.csv`;
      }
      const baseOwnState =
        (dataMask[props.id]?.ownState as Record<string, unknown>) || {};
      const state = getChartStateWithFallback(
        chartState as { state?: JsonObject } | undefined,
        formData,
        sliceVizType,
      );

      const exportOwnState = state
        ? {
            ...baseOwnState,
            ...convertChartStateToOwnState(sliceVizType, state, {
              forExport: true,
            }),
          }
        : baseOwnState;

      // header filters narrow the file, but only a paginated count includes them
      const { agGridFilterModel } = exportOwnState as JsonObject;
      if (
        !(formData as JsonObject).server_pagination &&
        Object.keys(agGridFilterModel ?? {}).length
      ) {
        limitWarning = undefined;
      }

      // one spinner message at a time: fetching, then downloading
      let progressId: string | undefined;
      // stays false when the download reason dialog is canceled
      let exportStarted = false;
      const showProgress = (message: string) => {
        if (progressId) boundActionCreators.removeToast(progressId);
        progressId = boundActionCreators.addInfoToast(message, {
          duration: 0,
          loading: true,
        }).payload.id;
      };
      if (fileKind && !shouldUseStreaming) {
        showProgress(
          actualRowCount && !isFullCSV
            ? t(
                'Fetching %s rows for the %s file…',
                Math.min(
                  actualRowCount,
                  rowLimit || actualRowCount,
                ).toLocaleString(),
                fileKind,
              )
            : t('Fetching rows for the %s file…', fileKind),
        );
      }

      try {
        const isTablePDF = format === 'pdf';
        await exportChart({
          formData:
            exportFormData as unknown as import('@superset-ui/core').QueryFormData,
          // 'results' + json makes the table query all rows, not one page
          resultType: isTablePDF ? 'results' : resultType,
          resultFormat: isTablePDF ? 'json' : format,
          ownState: exportOwnState,
          filename,
          onResponseBlob: isTablePDF
            ? (blob: Blob) => saveTablePDF(blob, filename)
            : undefined,
          onDownloadStart: fileKind
            ? () => {
                exportStarted = true;
                showProgress(t('Downloading the %s file…', fileKind));
              }
            : undefined,
          onStartStreamingExport: shouldUseStreaming
            ? (exportParams: JsonObject) => {
                streamingLimitWarning.current = limitWarning;
                setIsStreamingModalVisible(true);
                startExport({
                  ...(exportParams as Record<string, unknown>),
                  filename,
                  expectedRows: actualRowCount,
                } as Parameters<typeof startExport>[0]);
              }
            : null,
        });
        if (exportStarted) addLimitWarning(limitWarning);
      } catch (error) {
        const exportError = error as Error & {
          status?: number;
          statusText?: string;
          response?: { status?: number };
        };
        const status = exportError.status || exportError.response?.status;
        if (status === 413) {
          boundActionCreators.addDangerToast(
            t(
              'The chart data is too large to download. Please try reducing the date range, limiting rows, or using fewer columns.',
            ),
          );
        } else {
          const errorMessage =
            exportError.message ||
            exportError.statusText ||
            t(
              'Failed to export chart data. Please try again or contact your administrator.',
            );
          boundActionCreators.addDangerToast(errorMessage);
        }
      } finally {
        if (progressId) boundActionCreators.removeToast(progressId);
      }
    },
    [
      sliceSliceId,
      sliceVizType,
      isCached,
      datasource?.type,
      formData,
      maxRows,
      dataMaskOwnState,
      chartState,
      props.id,
      boundActionCreators.logEvent,
      boundActionCreators.addDangerToast,
      addLimitWarning,
      boundActionCreators.addInfoToast,
      boundActionCreators.removeToast,
      queriesResponse,
      startExport,
      resetExport,
      streamingThreshold,
      saveTablePDF,
      pdfRowLimit,
    ],
  );

  const exportCSV = useCallback(
    (_sliceId?: number, filename?: string) => {
      exportTable('csv', false, false, filename);
    },
    [exportTable],
  );

  const exportFullCSV = useCallback(
    (_sliceId?: number, filename?: string) => {
      exportTable('csv', true, false, filename);
    },
    [exportTable],
  );

  const exportPivotCSV = useCallback(
    (_sliceId?: number, filename?: string) => {
      exportTable('csv', false, true, filename);
    },
    [exportTable],
  );

  const exportTablePDF = useCallback(
    async (_sliceId?: number, filename?: string, onUndrawable?: () => void) => {
      if (pdfProgressId.current) return; // already exporting
      pdfFallback.current = onUndrawable;
      // the rows leave as JSON, which the server does not gate, so ask here
      if (isDownloadReasonRequired()) {
        const reason = await requestDownloadReason();
        if (reason === null) return;
        boundActionCreators.logEvent(LOG_ACTIONS_CHART_DOWNLOAD_AS_PDF, {
          chartId: sliceSliceId,
          download_reason: reason,
        });
      }
      // a paginated table's second query is the count of all its rows
      const total = (queriesResponse?.[1] as JsonObject)?.data?.[0]?.rowcount;
      showPDFProgress(
        total
          ? t(
              'Fetching %s rows for the PDF…',
              Math.min(total, pdfRowLimit).toLocaleString(),
            )
          : t('Fetching rows for the PDF…'),
      );
      try {
        await exportTable('pdf', false, false, filename);
      } finally {
        showPDFProgress();
      }
    },
    [
      exportTable,
      showPDFProgress,
      queriesResponse,
      pdfRowLimit,
      sliceSliceId,
      boundActionCreators.logEvent,
    ],
  );

  const exportXLSX = useCallback(
    (_sliceId?: number, filename?: string) => {
      exportTable('xlsx', false, false, filename);
    },
    [exportTable],
  );

  const exportFullXLSX = useCallback(
    (_sliceId?: number, filename?: string) => {
      exportTable('xlsx', true, false, filename);
    },
    [exportTable],
  );

  const forceRefresh = useCallback(() => {
    boundActionCreators.logEvent(LOG_ACTIONS_FORCE_REFRESH_CHART, {
      slice_id: sliceSliceId,
      is_cached: isCached,
    });
    return boundActionCreators.refreshChart(
      chart?.id ?? props.id,
      true,
      props.dashboardId,
    );
  }, [
    boundActionCreators.refreshChart,
    chart?.id,
    props.dashboardId,
    sliceSliceId,
    isCached,
    boundActionCreators.logEvent,
  ]);

  if (!chart || (slice as unknown) === EMPTY_OBJECT) {
    return <MissingChart height={getChartHeight()} />;
  }

  const isLoading = chartStatus === 'loading';
  const cachedDttm: string[] =
    queriesResponse?.map(
      // eslint-disable-next-line camelcase
      (q: JsonObject) => q.cached_dttm as string,
    ) || [];
  const cacheTimeout: (number | null)[] =
    queriesResponse?.map(
      // eslint-disable-next-line camelcase
      (q: JsonObject) => (q.cache_timeout as number | null | undefined) ?? null,
    ) || [];

  // Build slice header shape matching SliceHeaderControlsProps
  // A panel can override the chart's name for this dashboard, and the override
  // has no translation of its own -- so the localized value only applies while
  // the panel is showing the canonical name. Same rule as the header title.
  const displayName =
    props.sliceName === slice.slice_name
      ? (slice.localized_name ?? slice.slice_name)
      : props.sliceName;

  const sliceForHeader = {
    description: slice.description || '',
    viz_type: slice.viz_type,
    slice_name: slice.slice_name,
    display_name: displayName,
    slice_id: slice.slice_id,
    slice_description: '',
    datasource: slice.form_data?.datasource || '',
  };

  return (
    <SliceContainer
      className="chart-slice"
      data-test="chart-grid-component"
      data-test-chart-id={props.id}
      data-test-viz-type={slice.viz_type}
      data-test-chart-name={slice.slice_name}
    >
      <SliceHeader
        ref={headerRef}
        slice={sliceForHeader}
        isExpanded={isExpanded}
        isCached={isCached as boolean[]}
        cachedDttm={cachedDttm as string[]}
        cacheTimeout={cacheTimeout}
        queriedDttm={queriedDttm as string | null | undefined}
        updatedDttm={chartUpdateEndTime ?? null}
        toggleExpandSlice={boundActionCreators.toggleExpandSlice}
        forceRefresh={forceRefresh}
        editMode={editMode}
        annotationQuery={annotationQuery}
        logExploreChart={logExploreChart}
        logEvent={boundActionCreators.logEvent}
        exportCSV={exportCSV}
        exportPivotCSV={exportPivotCSV}
        exportXLSX={exportXLSX}
        exportTablePDF={exportTablePDF}
        exportFullCSV={exportFullCSV}
        exportFullXLSX={exportFullXLSX}
        updateSliceName={(name: string) =>
          props.updateSliceName(props.id, name)
        }
        sliceName={props.sliceName}
        localizedName={
          props.sliceName === slice.slice_name
            ? slice.localized_name
            : undefined
        }
        supersetCanExplore={supersetCanExplore}
        supersetCanShare={supersetCanShare}
        supersetCanDownload={supersetCanDownload}
        componentId={props.componentId}
        dashboardId={props.dashboardId}
        filters={getActiveFilters() || EMPTY_OBJECT}
        addSuccessToast={boundActionCreators.addSuccessToast}
        addDangerToast={boundActionCreators.addDangerToast}
        addWarningToast={boundActionCreators.addWarningToast}
        handleToggleFullSize={props.handleToggleFullSize}
        isFullSize={props.isFullSize}
        chartStatus={chartStatus || ''}
        formData={
          formData as unknown as import('@superset-ui/core').QueryFormData
        }
        exploreUrl=""
        width={width}
        height={getHeaderHeight()}
        exportPivotExcel={
          ((tableSelector: string, sliceName: string) =>
            exportPivotExcel(
              tableSelector,
              sliceName,
              boundActionCreators.addWarningToast,
            )) as unknown as (arg0: string) => void
        }
        chartHolderRef={props.chartHolderRef}
        ownState={ownState}
      />

      {/*
          This usage of dangerouslySetInnerHTML is safe since it is being used to render
          markdown that is sanitized with nh3. See:
             https://github.com/apache/superset/pull/4390
          and
             https://github.com/apache/superset/pull/23862
        */}
      {isExpanded && slice.description_markdown && (
        <aside
          className="slice_description bs-callout bs-callout-default"
          ref={descriptionRef}
          // eslint-disable-next-line react/no-danger
          dangerouslySetInnerHTML={{
            __html: slice.description_markdown,
          }}
        />
      )}

      <ChartWrapper
        className={cx('dashboard-chart')}
        // `aria-label` is not allowed on a generic div, so name the wrapper
        // only when there is a description, and give it a role that can be named.
        {...(slice.description
          ? { role: 'figure', 'aria-label': slice.description }
          : {})}
      >
        {isLoading && !suppressLoadingSpinner && (
          <ChartOverlay
            style={{
              width,
              height: getChartHeight(),
            }}
          />
        )}

        {hold.heldView === 'loading' && hold.hasChartOnScreen && (
          <ChartOverlay
            data-test="chart-held"
            style={{
              width,
              height: getChartHeight(),
            }}
          >
            <Loading size="s" muted />
          </ChartOverlay>
        )}
        {hold.showHeldPlaceholder ? (
          <HeldChartPlaceholder
            view={hold.heldView}
            width={width}
            height={getChartHeight()}
          />
        ) : (
          <ChartContainer
            width={width}
            height={getChartHeight()}
            addFilter={addFilter}
            onFilterMenuOpen={handleFilterMenuOpen}
            onFilterMenuClose={handleFilterMenuClose}
            annotationData={chart.annotationData ?? undefined}
            chartAlert={chart.chartAlert ?? undefined}
            chartId={props.id}
            chartStatus={chartStatus ?? undefined}
            chartStackTrace={chart.chartStackTrace ?? undefined}
            datasource={chartDatasource}
            dashboardId={props.dashboardId}
            initialValues={EMPTY_OBJECT}
            formData={
              formData as unknown as import('@superset-ui/core').QueryFormData
            }
            ownState={ownState}
            queriesResponse={chart.queriesResponse ?? null}
            latestQueryFormData={chart.latestQueryFormData}
            timeout={timeout}
            triggerQuery={
              hold.releasedTriggerQuery && !waitingForTemporalMetadata
            }
            vizType={slice.viz_type}
            sliceName={displayName || undefined}
            setControlValue={props.setControlValue ?? NOOP}
            datasetsStatus={
              datasetsStatus as 'loading' | 'error' | 'complete' | undefined
            }
            isInView={props.isInView}
            emitCrossFilters={emitCrossFilters}
            hasCrossFilterTargets={hasCrossFilterTargets}
            onChartStateChange={handleChartStateChange}
            suppressLoadingSpinner={suppressLoadingSpinner}
            filterState={dataMask[props.id]?.filterState}
          />
        )}
      </ChartWrapper>

      {!isLoading && showChartTimestamps && queriedDttm != null && (
        <LastQueriedLabel queriedDttm={queriedDttm} />
      )}

      <StreamingExportModal
        visible={isStreamingModalVisible}
        onCancel={() => {
          cancelExport();
          streamingLimitWarning.current = undefined;
          setIsStreamingModalVisible(false);
          resetExport();
        }}
        onRetry={retryExport}
        onDownload={handleDownloadComplete}
        progress={progress}
      />
    </SliceContainer>
  );
};

export default memo(Chart, (prevProps: ChartProps, nextProps: ChartProps) => {
  if (prevProps.cacheBusterProp !== nextProps.cacheBusterProp) {
    return false;
  }
  return !!(
    !nextProps.isComponentVisible ||
    (prevProps.componentId === nextProps.componentId &&
      prevProps.isComponentVisible &&
      prevProps.isInView === nextProps.isInView &&
      prevProps.id === nextProps.id &&
      prevProps.dashboardId === nextProps.dashboardId &&
      prevProps.extraControls === nextProps.extraControls &&
      prevProps.handleToggleFullSize === nextProps.handleToggleFullSize &&
      prevProps.isFullSize === nextProps.isFullSize &&
      prevProps.setControlValue === nextProps.setControlValue &&
      prevProps.sliceName === nextProps.sliceName &&
      prevProps.updateSliceName === nextProps.updateSliceName &&
      prevProps.width === nextProps.width &&
      prevProps.height === nextProps.height)
  );
});
