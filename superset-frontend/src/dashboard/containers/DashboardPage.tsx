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
  createContext,
  FC,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';
import { lazyWithRetry } from 'src/utils/lazyWithRetry';
import { Global } from '@emotion/react';
import { useHistory } from 'react-router-dom';
import { t } from '@apache-superset/core/translation';
import { styled, useTheme } from '@apache-superset/core/theme';
import { Alert } from '@apache-superset/core/components';
import { useDispatch, useSelector, useStore } from 'react-redux';
import type { AppDispatch } from 'src/views/store';
import { createSelector } from '@reduxjs/toolkit';
import useDashboardFilterSync from 'src/dashboard/useDashboardFilterSync';
import { useToasts } from 'src/components/MessageToasts/withToasts';
import { Button, EmptyState, Loading } from '@superset-ui/core/components';
import {
  useDashboard,
  useDashboardCharts,
  useDashboardDatasets,
} from 'src/hooks/apiResources';
import { ResourceStatus } from 'src/hooks/apiResources/apiResources';
import { hydrateDashboard } from 'src/dashboard/actions/hydrate';
import { clearDashboardHistory } from 'src/dashboard/actions/dashboardLayout';
import { setDatasources } from 'src/dashboard/actions/datasources';
import {
  provenSemanticDatasets,
  replaceDashboardSemanticDatasets,
} from 'src/dashboard/actions/dashboardInfo';
import injectCustomCss from 'src/dashboard/util/injectCustomCss';
import {
  getAllActiveFilters,
  getRelevantDataMask,
} from 'src/dashboard/util/activeAllDashboardFilters';
import { getActiveFilters } from 'src/dashboard/util/activeDashboardFilters';
import { LocalStorageKeys, setItem } from 'src/utils/localStorageHelpers';
import { URL_PARAMS } from 'src/constants';
import { getUrlParam } from 'src/utils/urlUtils';
import { sanitizeDocumentTitle } from 'src/utils/sanitizeDocumentTitle';
import {
  setDatasetsStatus,
  setDirectPathToChild,
} from 'src/dashboard/actions/dashboardState';
import getLocationHash from 'src/dashboard/util/getLocationHash';
import { fetchTimeRangeLimits } from 'src/dashboard/actions/timeRangeLimits';
import {
  DASHBOARD_HEADER_ID,
  DashboardStandaloneMode,
} from 'src/dashboard/util/constants';
import {
  fetchDefaultSavedView,
  openDefaultSavedView,
  openDefaultSavedViewWhenListed,
  savedViewsLoaded,
  type SavedViewsList,
} from 'src/dashboard/actions/savedViews';
import { useSavedViewsAvailable } from 'src/dashboard/components/nativeFilters/FilterBar/SavedViews/useSavedViews';
import type { SavedView } from 'src/dashboard/components/nativeFilters/FilterBar/SavedViews/types';
import { isCurrentUserBot } from 'src/utils/isBot';
import { isEmbedded } from 'src/dashboard/util/isEmbedded';
import {
  fetchFilterValue,
  fetchPermalinkValue,
} from 'src/dashboard/components/nativeFilters/FilterBar/keyValue';
import DashboardContainer from 'src/dashboard/containers/Dashboard';
import CrudThemeProvider from 'src/components/CrudThemeProvider';
import { triggerQuery } from 'src/components/Chart/chartAction';
import useStopChartQueriesOnLeave, {
  getRunningChartQuery,
  type RunningChartQuery,
} from 'src/components/Chart/useStopChartQueriesOnLeave';
import type { DashboardChartStates } from 'src/dashboard/types/chartState';
import { DashboardDatasetsContext } from 'src/dashboard/contexts/DashboardDatasetsContext';

import {
  loadSharedFilterState,
  SharedStateResult,
} from 'src/dashboard/util/loadSharedFilterState';
import {
  holdFilterKeyPublish,
  resetFilterKeyHold,
  subscribeFilterKeyPublishRelease,
  subscribeViewerFilterChange,
} from 'src/dashboard/util/sharedFilterStateHold';
import {
  FilterConfigEntry,
  loadSavedDashboardFilters,
  saveDashboardFilters,
} from 'src/dashboard/util/dashboardFilterPersistence';
import { selectIsDashboardVersionPreviewActive } from 'src/features/versionHistory/reducer';
import { nanoid } from 'nanoid';
import type { ActiveFilters } from '../types';
import { RootState } from '../types';
import {
  chartContextMenuStyles,
  filterCardPopoverStyle,
  focusStyle,
  headerStyles,
  chartHeaderStyles,
} from '../styles';
import SyncDashboardState, {
  getDashboardContextLocalStorage,
} from '../components/SyncDashboardState';
import { AutoRefreshProvider } from '../contexts/AutoRefreshContext';
import useSyncActiveTabsToUrl, {
  parseActiveTabsParam,
} from '../hooks/useSyncActiveTabsToUrl';
import {
  DataMaskStateWithId,
  Filter,
  NO_TIME_RANGE,
  PartialFilters,
  SupersetApiError,
} from '@superset-ui/core';
import type { DashboardPermalinkValue } from 'src/dashboard/types';
import { RoutePaths } from 'src/views/routePaths';
import {
  parseRisonFilters,
  risonFiltersToExtraFormDataFilters,
  getRisonFilterParam,
  prettifyRisonFilterUrl,
  injectRisonFiltersIntelligently,
  updateUrlWithUnmatchedFilters,
  RISON_UNMATCHED_DATAMASK_ID,
} from '../util/risonFilters';

type NativeFilterConfigEntry = Partial<Filter> & { id: string };

export const DashboardPageIdContext = createContext('');

const DashboardBuilder = lazyWithRetry(
  () =>
    import(
      /* webpackChunkName: "DashboardContainer" */
      /* webpackPreload: true */
      'src/dashboard/components/DashboardBuilder/DashboardBuilder'
    ),
);

type SharedStateNotice = 'failed' | 'expired';

type SharedStateSource =
  | { kind: 'permalink'; key: string }
  | { kind: 'filterKey'; key: string; dashboardId: number };

const LoadingMessage = styled.output`
  ${({ theme }) => `
    position: absolute;
    left: 50%;
    top: calc(50% + ${theme.sizeUnit * 12}px);
    transform: translateX(-50%);
    color: ${theme.colorTextSecondary};
  `}
`;

type SharedState = {
  dataMask: DataMaskStateWithId;
  activeTabs?: string[] | null;
  chartStates?: DashboardChartStates | null;
  anchor?: string;
  linkTimeFilters?: Record<string, string>;
};

const timeFilterValue = (mask?: { filterState?: { value?: unknown } }) =>
  (mask?.filterState?.value as string | undefined) || NO_TIME_RANGE;

/**
 * The Time Range filters a link set to something other than their default,
 * with the value it set. A link holding the default can't be told apart
 * from the saved default, and the app writes its own filter key into the
 * URL of every signed-in view.
 */
const linkTimeFilterValues = (
  linkMask: DataMaskStateWithId | undefined,
  filterConfig: NativeFilterConfigEntry[],
  ids?: string[],
): Record<string, string> => {
  if (!linkMask) return {};
  const linkedIds = ids ?? Object.keys(linkMask);
  return Object.fromEntries(
    filterConfig
      .filter(
        filter =>
          filter.filterType === 'filter_time' &&
          linkedIds.includes(filter.id) &&
          linkMask[filter.id] &&
          timeFilterValue(linkMask[filter.id]) !==
            timeFilterValue(filter.defaultDataMask),
      )
      .map(filter => [filter.id, timeFilterValue(linkMask[filter.id])]),
  );
};

const toSharedState = (
  source: SharedStateSource,
  value: unknown,
): SharedState => {
  if (source.kind === 'filterKey') {
    return { dataMask: (value as DataMaskStateWithId | null) ?? {} };
  }
  const state = (value as DashboardPermalinkValue | null)?.state;
  if (!state) return { dataMask: {} };
  return {
    dataMask: state.dataMask,
    activeTabs: state.activeTabs,
    anchor: state.anchor,
    chartStates: state.chartStates as DashboardChartStates | undefined,
  };
};

const fetchSharedState = (source: SharedStateSource, signal: AbortSignal) =>
  source.kind === 'permalink'
    ? loadSharedFilterState(s => fetchPermalinkValue(source.key, s), signal)
    : loadSharedFilterState(
        s => fetchFilterValue(source.dashboardId, source.key, s),
        signal,
      );

type PageProps = {
  idOrSlug: string;
  /** Called when the dashboard or its charts fail to load. */
  onLoadError?: (error: unknown) => void;
};

// TODO: move to Dashboard.jsx when it's refactored to functional component
const selectRelevantDatamask = createSelector(
  (state: RootState) => state.dataMask, // the first argument accesses relevant data from global state
  dataMask => getRelevantDataMask(dataMask, 'ownState'), // the second parameter conducts the transformation
);

const selectChartConfiguration = (state: RootState) =>
  state.dashboardInfo.metadata?.chart_configuration;
const selectNativeFilters = (state: RootState) => state.nativeFilters.filters;
const selectDataMask = (state: RootState) => state.dataMask;
const selectAllSliceIds = (state: RootState) => state.dashboardState.sliceIds;
// TODO: move to Dashboard.jsx when it's refactored to functional component
const selectActiveFilters = createSelector(
  [
    selectChartConfiguration,
    selectNativeFilters,
    selectDataMask,
    selectAllSliceIds,
  ],
  (chartConfiguration, nativeFilters, dataMask, allSliceIds) => ({
    ...getActiveFilters(),
    ...getAllActiveFilters({
      // eslint-disable-next-line camelcase
      chartConfiguration,
      nativeFilters,
      dataMask,
      allSliceIds,
    }),
  }),
);

type SavedViewsPrefetch = {
  dashboardId: number;
  list: SavedViewsList | null;
  settled: boolean;
  promise: Promise<SavedViewsList | null>;
};

export const DashboardPage: FC<PageProps> = ({
  idOrSlug,
  onLoadError,
}: PageProps) => {
  const theme = useTheme();
  const dispatch = useDispatch<AppDispatch>();
  const history = useHistory();
  const dashboardPageId = useMemo(() => nanoid(), []);
  const hasDashboardInfoInitiated = useSelector<RootState, boolean>(
    ({ dashboardInfo }) =>
      dashboardInfo && Object.keys(dashboardInfo).length > 0,
  );
  const reduxTheme = useSelector(
    (state: RootState) => state.dashboardInfo.theme,
  );
  const { addDangerToast } = useToasts();
  const store = useStore<RootState>();
  // Leaving the dashboard (closing the tab, reloading, or navigating elsewhere
  // in the app, including to another dashboard) while charts are still
  // loading would otherwise leave their queries running in the database with
  // nobody waiting for the results.
  useStopChartQueriesOnLeave(
    () =>
      Object.values(store.getState().charts ?? {})
        .map(getRunningChartQuery)
        .filter((query): query is RunningChartQuery => query !== null),
    {
      leaveKey: idOrSlug,
      onRestore: stopped =>
        stopped.forEach(({ chartId }) => {
          if (chartId !== undefined) {
            dispatch(triggerQuery(true, chartId));
          }
        }),
    },
  );
  const { result: dashboard, error: dashboardApiError } =
    useDashboard(idOrSlug);
  const { result: charts, error: chartsApiError } =
    useDashboardCharts(idOrSlug);
  const {
    result: datasets,
    error: datasetsApiError,
    status,
  } = useDashboardDatasets(idOrSlug);
  const isDashboardHydrated = useRef(false);
  // Id of the dashboard whose hydration (including any permalink lookup) has
  // completed in this page instance. `dashboardInfo.id` alone can still belong
  // to a previously viewed dashboard.
  const [hydratedLoadId, setHydratedLoadId] = useState<number>();
  const [sharedStateNotice, setSharedStateNotice] =
    useState<SharedStateNotice | null>(null);
  const [isLoadingSharedState, setIsLoadingSharedState] = useState(false);
  const [isRetryingSharedState, setIsRetryingSharedState] = useState(false);
  const sharedStateSource = useRef<SharedStateSource | null>(null);
  // Tabs requested by the link itself, captured when the page loads. Once the
  // dashboard is hydrated the address bar holds whatever tab the page selected,
  // so a retry must not read `active_tabs` from it again.
  const linkActiveTabs = useRef<string[]>([]);
  // Bumped when a retry replaces the shared state. Components such as `Tabs`
  // read the active tabs from the store only when they mount, so the builder
  // is mounted again to show the tabs the retried state selects.
  const [retryHydrations, setRetryHydrations] = useState(0);
  const retryController = useRef<AbortController | null>(null);
  // Whether this dashboard's filter selections may be saved for the viewer.
  // Only selections the viewer made are saved: saving starts suspended on
  // every load and resumes once the viewer changes a filter. Until then the
  // filters hold defaults, state from a shared link (permalink, filter key or
  // URL filters) or a version preview, none of which may replace the
  // viewer's saved selections.
  const [filterPersistence, setFilterPersistence] = useState<{
    dashboardId: number;
    suspended: boolean;
  } | null>(null);

  const currentDashboardDatasets = useSelector(
    (state: RootState) => state.dashboardInfo.semanticDatasets,
  );
  const semanticDatasetsGeneration = useSelector(
    (state: RootState) => state.dashboardInfo.semanticDatasetsGeneration ?? 0,
  );
  const datasetRequest = useRef<{
    dashboardId: number;
    generation: number;
  } | null>(null);
  const previousDatasetsStatus = useRef<ResourceStatus | null>(null);

  const error = dashboardApiError || chartsApiError;
  const isNotFoundError = (error as SupersetApiError | null)?.status === 404;
  const isForbiddenError = (error as SupersetApiError | null)?.status === 403;
  const isUnavailableError = isNotFoundError || isForbiddenError;

  // Other errors are thrown below, to the error boundary, so this effect only
  // ever runs for the 403/404 page; the boundary reports the rest.
  useEffect(() => {
    if (error) onLoadError?.(error);
  }, [error, onLoadError]);
  const readyToRender = Boolean(dashboard && charts);
  const { dashboard_title, id = 0 } = dashboard || {};

  // The live title is edited in Redux and persisted via an in-SPA save with no
  // full reload, so the useDashboard() API result can be stale. Track the live
  // title so the browser tab stays in sync after a rename.
  const liveDashboardTitle = useSelector<RootState, string | undefined>(
    state => state.dashboardLayout?.present?.[DASHBOARD_HEADER_ID]?.meta?.text,
  );
  // Only trust the live layout title once the layout belongs to the dashboard
  // being shown. During SPA dashboard-to-dashboard navigation the previous
  // dashboard's layout lingers until the new one hydrates, so fall back to the
  // freshly fetched API title until the hydrated dashboard matches.
  const hydratedDashboardId = useSelector<RootState, number | undefined>(
    state => state.dashboardInfo?.id,
  );
  useDashboardFilterSync(hydratedDashboardId === id ? id : undefined);
  const userId = useSelector<RootState, number | undefined>(
    state => state.user?.userId,
  );
  const savedViewsAvailable = useSavedViewsAvailable();
  const isVersionPreviewActive = useSelector(
    selectIsDashboardVersionPreviewActive,
  );
  const isVersionPreviewActiveRef = useRef(isVersionPreviewActive);
  isVersionPreviewActiveRef.current = isVersionPreviewActive;
  const pageTitle =
    (hydratedDashboardId === id ? liveDashboardTitle : undefined) ||
    dashboard_title;

  // Get CSS from dashboardInfo (unified properties location)
  const css =
    useSelector((state: RootState) => state.dashboardInfo.css) ||
    dashboard?.css;

  useEffect(() => {
    // mark tab id as redundant when user closes browser tab - a new id will be
    // generated next time user opens a dashboard and the old one won't be reused
    const handleTabClose = () => {
      const dashboardsContexts = getDashboardContextLocalStorage();
      setItem(LocalStorageKeys.DashboardExploreContext, {
        ...dashboardsContexts,
        [dashboardPageId]: {
          ...dashboardsContexts[dashboardPageId],
          isRedundant: true,
        },
      });
    };
    window.addEventListener('beforeunload', handleTabClose);
    return () => {
      window.removeEventListener('beforeunload', handleTabClose);
    };
  }, [dashboardPageId]);

  useEffect(() => {
    dispatch(setDatasetsStatus(status));
  }, [dispatch, status]);

  useEffect(() => {
    if (id) {
      dispatch(fetchTimeRangeLimits(id));
    }
  }, [dispatch, id]);

  // The marker belongs to a single load, so a new `idOrSlug` (even one that
  // resolves to the same dashboard id) starts without it.
  useEffect(() => {
    setHydratedLoadId(undefined);
  }, [idOrSlug]);

  const hydrateWithState = ({
    dataMask,
    activeTabs,
    chartStates,
    anchor,
    linkTimeFilters,
  }: SharedState) => {
    if (!isDashboardHydrated.current) {
      isDashboardHydrated.current = true;
    }
    dispatch(
      hydrateDashboard({
        history,
        dashboard: dashboard!,
        charts: charts!,
        activeTabs: activeTabs ?? null,
        dataMask,
        chartStates: chartStates ?? null,
        linkTimeFilters,
      } as unknown as Parameters<typeof hydrateDashboard>[0]),
    );
    dispatch(clearDashboardHistory());
    setHydratedLoadId(id);

    // Scroll to anchor element if specified in permalink state
    if (anchor) {
      // Use setTimeout to ensure the DOM has been updated after hydration
      setTimeout(() => {
        const element = document.getElementById(anchor);
        if (element) {
          element.scrollIntoView({ behavior: 'smooth' });
        }
      }, 0);
    }
  };
  const hydrateWithStateRef = useRef(hydrateWithState);
  hydrateWithStateRef.current = hydrateWithState;
  const filterConfigRef = useRef<NativeFilterConfigEntry[]>([]);
  filterConfigRef.current = (dashboard?.metadata?.native_filter_configuration ??
    []) as NativeFilterConfigEntry[];

  // A personal default view wins over the last used selections, unless the
  // link carries filter state. Reports, alerts and thumbnails render as a real
  // user in a headless browser, so they never get that user's personal view.
  // The list is requested while the dashboard itself loads and never delays
  // hydration: a default that arrives later is applied afterwards.
  const savedViewsPrefetch = useRef<SavedViewsPrefetch | null>(null);
  useEffect(() => {
    savedViewsPrefetch.current = null;
    if (
      !id ||
      userId == null ||
      !savedViewsAvailable ||
      isEmbedded() ||
      isCurrentUserBot() ||
      Number(getUrlParam(URL_PARAMS.standalone)) ===
        DashboardStandaloneMode.Report ||
      getUrlParam(URL_PARAMS.permalinkKey) ||
      getUrlParam(URL_PARAMS.nativeFiltersKey) ||
      getUrlParam(URL_PARAMS.nativeFilters) ||
      getRisonFilterParam()
    )
      return undefined;
    const controller = new AbortController();
    const prefetch: SavedViewsPrefetch = {
      dashboardId: id,
      list: null,
      settled: false,
      promise: fetchDefaultSavedView(id, controller.signal)
        .then(
          list => {
            prefetch.list = list;
            return list;
          },
          // The dashboard opens without the default view rather than failing.
          () => null,
        )
        .finally(() => {
          prefetch.settled = true;
        }),
    };
    savedViewsPrefetch.current = prefetch;
    return () => controller.abort();
  }, [id, userId, savedViewsAvailable]);

  useEffect(() => {
    let cancelled = false;
    const controller = new AbortController();
    // eslint-disable-next-line consistent-return
    async function getDataMaskApplied() {
      const permalinkKey = getUrlParam(URL_PARAMS.permalinkKey);
      const nativeFilterKeyValue = getUrlParam(URL_PARAMS.nativeFiltersKey);
      const isOldRison = getUrlParam(URL_PARAMS.nativeFilters);
      linkActiveTabs.current = parseActiveTabsParam(
        getUrlParam(URL_PARAMS.activeTabs),
      );

      // activeTabs is initialized with undefined so that it doesn't override
      // the currently stored value when hydrating
      let { dataMask, activeTabs, chartStates, anchor }: SharedState = {
        dataMask: {},
      };
      let notice: SharedStateNotice | null = null;
      let linkTimeFilters: Record<string, string> = {};
      const source: SharedStateSource | null = permalinkKey
        ? { kind: 'permalink', key: permalinkKey }
        : nativeFilterKeyValue
          ? { kind: 'filterKey', key: nativeFilterKeyValue, dashboardId: id }
          : null;
      sharedStateSource.current = source;
      // A new load (first render or another dashboard) starts clean: no hold
      // from a previous link, no banner, and no stale loading/retry flags left
      // by a cancelled load.
      resetFilterKeyHold();
      setSharedStateNotice(null);
      setIsLoadingSharedState(false);
      setIsRetryingSharedState(false);
      if (source) {
        setIsLoadingSharedState(true);
        const result = await fetchSharedState(source, controller.signal);
        if (cancelled) return null;
        setIsLoadingSharedState(false);
        if (result.status === 'ok') {
          ({ dataMask, activeTabs, chartStates, anchor } = toSharedState(
            source,
            result.value,
          ));
          linkTimeFilters = linkTimeFilterValues(
            dataMask,
            filterConfigRef.current,
          );
        } else {
          notice = result.status === 'expired' ? 'expired' : 'failed';
        }
      }
      if (notice && source) {
        holdFilterKeyPublish(source.key);
        setSharedStateNotice(notice);
      }
      // An explicit active_tabs param holds the latest tab state, so it takes
      // precedence over the one stored in a permalink
      if (linkActiveTabs.current.length > 0) {
        activeTabs = linkActiveTabs.current;
        // A click path left over from a previous visit would otherwise outrank
        // the tabs requested by the URL. Deep links (hash, focused chart) still
        // win, as hydration derives their path itself.
        if (
          !getLocationHash() &&
          !getUrlParam(URL_PARAMS.dashboardFocusedChart)
        ) {
          dispatch(setDirectPathToChild([]));
        }
      }
      const risonFilterParam = getRisonFilterParam();
      // Filter state carried by the link always wins, even when it failed to
      // load (the banner then promises the default view).
      const opensWithLinkFilters = Boolean(
        source || isOldRison || risonFilterParam,
      );
      // Otherwise restore the viewer's own last selections. Guests (embedded
      // dashboards) have no stable identity, so nothing is saved for them.
      if (!opensWithLinkFilters && userId != null) {
        dataMask =
          loadSavedDashboardFilters({
            dashboardId: id,
            userId,
            filterConfig: (dashboard?.metadata?.native_filter_configuration ??
              []) as FilterConfigEntry[],
          }) ?? dataMask;
      }
      // Use the default view in hydration when its lookup already finished;
      // otherwise hydrate now and apply it once it arrives.
      const prefetch =
        !opensWithLinkFilters && savedViewsPrefetch.current?.dashboardId === id
          ? savedViewsPrefetch.current
          : null;
      let defaultView: SavedView | null = null;
      if (prefetch?.settled && prefetch.list) {
        const { views, maxCount, defaultView: storedDefault } = prefetch.list;
        dispatch(savedViewsLoaded(id, views, maxCount));
        defaultView = storedDefault;
        if (defaultView) {
          dataMask = defaultView.data_mask as DataMaskStateWithId;
        }
      }
      if (isOldRison) {
        // Normalize legacy `currentState` → `filterState`. Pre-2021 URLs stored
        // per-filter selections under `currentState`; modern dataMask uses
        // `filterState`. Without this copy the filter panel shows no active
        // selections even though extraFormData still applies the query filter.
        if (typeof isOldRison === 'object' && isOldRison !== null) {
          dataMask = Object.fromEntries(
            Object.entries(
              isOldRison as Record<string, Record<string, unknown>>,
            ).map(([filterId, entry]) => [
              filterId,
              entry?.currentState && !entry?.filterState
                ? { ...entry, filterState: entry.currentState }
                : entry,
            ]),
          ) as DataMaskStateWithId;
          linkTimeFilters = linkTimeFilterValues(
            dataMask,
            filterConfigRef.current,
          );
        }
      }

      // Parse Rison URL filters with intelligent native filter injection
      if (risonFilterParam) {
        const risonFilters = parseRisonFilters(risonFilterParam);
        if (risonFilters.length > 0) {
          // Convert native filter config array to keyed object for lookup
          const filterConfigArray = (dashboard?.metadata
            ?.native_filter_configuration ?? []) as NativeFilterConfigEntry[];
          const nativeFilters: PartialFilters = {};
          filterConfigArray.forEach(filter => {
            nativeFilters[filter.id] = filter;
          });
          const injectionResult = injectRisonFiltersIntelligently(
            risonFilters,
            nativeFilters,
            dataMask,
          );

          const matchedIds = Object.keys(
            injectionResult.updatedDataMask,
          ).filter(
            filterId =>
              injectionResult.updatedDataMask[filterId] !==
              dataMask?.[filterId],
          );
          linkTimeFilters = {
            ...Object.fromEntries(
              Object.entries(linkTimeFilters).filter(
                ([filterId]) => !matchedIds.includes(filterId),
              ),
            ),
            ...linkTimeFilterValues(
              injectionResult.updatedDataMask,
              filterConfigArray,
              matchedIds,
            ),
          };
          dataMask = injectionResult.updatedDataMask;

          // Unmatched filters apply via a synthetic dataMask entry: because no
          // entry in `nativeFilters` claims this id, `getAllActiveFilters`
          // falls through to `allSliceIds` and the filters scope to every chart.
          if (injectionResult.unmatchedFilters.length > 0) {
            const extraFormDataFilters = risonFiltersToExtraFormDataFilters(
              injectionResult.unmatchedFilters,
            );

            dataMask = {
              ...dataMask,
              [RISON_UNMATCHED_DATAMASK_ID]: {
                id: RISON_UNMATCHED_DATAMASK_ID,
                extraFormData: { filters: extraFormDataFilters },
                filterState: {},
                ownState: {},
              },
            };
          }

          // Rewrite the URL to drop injected filters in a single step, keeping
          // only unmatched ones (and prettifying their encoding). Clauses
          // routed past a native filter are rewritten too, since they apply
          // under its column name and removing a URL Filters chip rebuilds the
          // rest from the URL. Going through react-router's history keeps
          // `history.location.search` in sync so `publishDataMask` doesn't
          // re-emit the original `f=`.
          if (injectionResult.matchedNativeFilter) {
            updateUrlWithUnmatchedFilters(
              injectionResult.unmatchedFilters,
              history,
            );
          }
          if (injectionResult.unmatchedFilters.length > 0) {
            prettifyRisonFilterUrl();
          }
        }
      }

      if (readyToRender) {
        setFilterPersistence({ dashboardId: id, suspended: true });
        hydrateWithState({
          dataMask,
          activeTabs,
          chartStates,
          anchor,
          linkTimeFilters,
        });
        if (defaultView) {
          dispatch(
            openDefaultSavedView(id, defaultView, controller.signal),
          ).catch(() => {
            // Keep the stored selections if datasource validation is unavailable.
          });
        } else if (prefetch && !prefetch.settled) {
          dispatch(
            openDefaultSavedViewWhenListed(
              id,
              prefetch.promise,
              controller.signal,
            ),
          ).catch(() => {
            // Keep the dashboard as hydrated if the default cannot be applied.
          });
        }
      }
      return null;
    }
    if (id && readyToRender) getDataMaskApplied();
    return () => {
      cancelled = true;
      controller.abort();
      retryController.current?.abort();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [readyToRender, id]);

  // Once the viewer changes a filter the saved state must not be re-applied
  // over their change, so the banner (and its Try again action) goes away.
  useEffect(
    () =>
      subscribeFilterKeyPublishRelease(() => {
        retryController.current?.abort();
        setIsRetryingSharedState(false);
        setSharedStateNotice(null);
      }),
    [],
  );

  // A filter change is the viewer's own choice, so saving resumes after it.
  // Changes made while a version preview is open don't count: the preview's
  // filter state is replaced again when it closes.
  useEffect(
    () =>
      subscribeViewerFilterChange(() => {
        if (isVersionPreviewActiveRef.current) return;
        setFilterPersistence(current =>
          current?.suspended ? { ...current, suspended: false } : current,
        );
      }),
    [],
  );

  // A version preview hydrates the snapshot's filters, and closing it restores
  // the live ones over several renders. Suspend saving from the moment a
  // preview opens until the viewer next changes a filter, so neither the
  // snapshot nor a half-restored state is saved.
  useEffect(() => {
    if (isVersionPreviewActive) {
      setFilterPersistence(current =>
        current && !current.suspended
          ? { ...current, suspended: true }
          : current,
      );
    }
  }, [isVersionPreviewActive]);

  const retrySharedState = useCallback(async () => {
    const source = sharedStateSource.current;
    if (!source) return;
    retryController.current?.abort();
    const controller = new AbortController();
    retryController.current = controller;
    setIsRetryingSharedState(true);
    const result: SharedStateResult<unknown> = await fetchSharedState(
      source,
      controller.signal,
    );
    if (controller.signal.aborted) return;
    setIsRetryingSharedState(false);
    if (result.status !== 'ok') {
      setSharedStateNotice(result.status === 'expired' ? 'expired' : 'failed');
      return;
    }
    const sharedState = toSharedState(source, result.value);
    // Same precedence as the first load: tabs named by the link win over the
    // ones stored with the shared state.
    if (linkActiveTabs.current.length > 0) {
      sharedState.activeTabs = linkActiveTabs.current;
    }
    hydrateWithStateRef.current({
      ...sharedState,
      linkTimeFilters: linkTimeFilterValues(
        sharedState.dataMask,
        filterConfigRef.current,
      ),
    });
    setRetryHydrations(count => count + 1);
    // The saved state is applied now, so the link's key may be updated again.
    resetFilterKeyHold();
    setSharedStateNotice(null);
  }, []);

  // Update document title when dashboard title changes
  useEffect(() => {
    if (pageTitle) {
      document.title = sanitizeDocumentTitle(pageTitle);
    }
  }, [pageTitle]);

  // Restore the app title on unmount. The title at mount is not a usable
  // fallback: a direct page load already has the server-rendered name in it.
  useEffect(
    () => () => {
      document.title = theme?.brandAppName || theme?.brandLogoAlt || 'Superset';
    },
    [theme?.brandAppName, theme?.brandLogoAlt],
  );

  useEffect(() => {
    if (typeof css === 'string') {
      // returning will clean up custom css
      // when dashboard unmounts or changes
      return injectCustomCss(css);
    }
    return () => {};
  }, [css]);

  useEffect(() => {
    if (dashboard?.id && hydratedDashboardId === dashboard.id) {
      if (
        datasetRequest.current?.dashboardId !== dashboard.id ||
        (status === ResourceStatus.Loading &&
          previousDatasetsStatus.current !== ResourceStatus.Loading)
      ) {
        datasetRequest.current = {
          dashboardId: dashboard.id,
          generation: semanticDatasetsGeneration,
        };
      }
      previousDatasetsStatus.current = status;
      dispatch(
        replaceDashboardSemanticDatasets(
          dashboard.id,
          status === ResourceStatus.Complete && !datasetsApiError
            ? provenSemanticDatasets(datasets)
            : null,
          undefined,
          false,
          datasetRequest.current.generation,
        ),
      );
    }
  }, [
    dashboard?.id,
    datasets,
    datasetsApiError,
    dispatch,
    hydratedDashboardId,
    semanticDatasetsGeneration,
    status,
  ]);

  useEffect(() => {
    if (datasetsApiError) {
      // Dashboard access failures also affect datasets; the page explains them.
      if (!isUnavailableError) {
        addDangerToast(
          t('Error loading chart datasources. Filters may not work correctly.'),
        );
      }
    } else {
      dispatch(setDatasources(datasets));
    }
  }, [
    addDangerToast,
    datasets,
    datasetsApiError,
    dispatch,
    isUnavailableError,
  ]);

  const relevantDataMask = useSelector(selectRelevantDatamask);
  const activeFilters = useSelector(selectActiveFilters);
  const liveDataMask = useSelector(selectDataMask);
  const nativeFilters = useSelector(selectNativeFilters);

  useSyncActiveTabsToUrl(
    readyToRender && hydratedLoadId === id && hydratedDashboardId === id,
  );

  useEffect(() => {
    if (
      userId == null ||
      !id ||
      // Redux must hold this dashboard's state, not a previous dashboard's
      // during navigation between dashboards.
      hydratedDashboardId !== id ||
      filterPersistence?.dashboardId !== id ||
      filterPersistence.suspended ||
      isVersionPreviewActive
    ) {
      return;
    }
    saveDashboardFilters({
      dashboardId: id,
      userId,
      dataMask: liveDataMask,
      filters: Object.values(nativeFilters) as FilterConfigEntry[],
    });
  }, [
    filterPersistence,
    hydratedDashboardId,
    id,
    isVersionPreviewActive,
    liveDataMask,
    nativeFilters,
    userId,
  ]);

  if (error && !isUnavailableError) throw error; // caught in error boundary

  const globalStyles = useMemo(
    () => [
      filterCardPopoverStyle(),
      headerStyles(theme),
      chartContextMenuStyles(theme),
      focusStyle(theme),
      chartHeaderStyles(theme),
    ],
    [theme],
  );

  if (error && !isUnavailableError) throw error; // caught in error boundary

  const DashboardBuilderComponent = useMemo(
    () => <DashboardBuilder key={retryHydrations} />,
    [retryHydrations],
  );

  if (isUnavailableError) {
    return (
      <EmptyState
        size="large"
        image="empty-dashboard.svg"
        title={
          isForbiddenError ? t('Forbidden') : t('This dashboard does not exist')
        }
        description={
          isForbiddenError
            ? t("You don't have access to this dashboard.")
            : t(
                'The dashboard you are looking for may have been deleted or moved.',
              )
        }
        buttonText={t('See all dashboards')}
        buttonAction={() => history.push(RoutePaths.DASHBOARD_LIST)}
      />
    );
  }

  return (
    <>
      <Global styles={globalStyles} />
      {readyToRender && hasDashboardInfoInitiated && hydratedLoadId === id ? (
        <>
          <SyncDashboardState dashboardPageId={dashboardPageId} />
          <DashboardPageIdContext.Provider value={dashboardPageId}>
            <DashboardDatasetsContext.Provider
              value={currentDashboardDatasets ?? null}
            >
              <CrudThemeProvider
                theme={reduxTheme !== undefined ? reduxTheme : dashboard?.theme}
              >
                <AutoRefreshProvider>
                  {sharedStateNotice && (
                    <Alert
                      type="warning"
                      showIcon
                      closable
                      onClose={() => setSharedStateNotice(null)}
                      message={
                        sharedStateNotice === 'expired'
                          ? t(
                              'The filters from this link have expired, so you’re seeing the default view.',
                            )
                          : t(
                              'We couldn’t load the filters from this link, so you’re seeing the default view.',
                            )
                      }
                      action={
                        sharedStateNotice === 'failed' ? (
                          <Button
                            loading={isRetryingSharedState}
                            onClick={retrySharedState}
                          >
                            {t('Try again')}
                          </Button>
                        ) : undefined
                      }
                    />
                  )}
                  <DashboardContainer
                    activeFilters={activeFilters as ActiveFilters}
                    ownDataCharts={relevantDataMask}
                  >
                    {DashboardBuilderComponent}
                  </DashboardContainer>
                </AutoRefreshProvider>
              </CrudThemeProvider>
            </DashboardDatasetsContext.Provider>
          </DashboardPageIdContext.Provider>
        </>
      ) : (
        <>
          <Loading />
          {isLoadingSharedState && (
            <LoadingMessage>
              {t('Loading the view shared with you…')}
            </LoadingMessage>
          )}
        </>
      )}
    </>
  );
};

export default DashboardPage;
