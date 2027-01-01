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
  FC,
  memo,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from 'react';

import { t } from '@apache-superset/core/translation';
import { Alert } from '@apache-superset/core/components';
import { logging } from '@apache-superset/core/utils';
import {
  ChartDataResponseResult,
  FeatureFlag,
  isFeatureEnabled,
  Behavior,
  DataMask,
  DatasourceType,
  ExtraFormData,
  getChartMetadataRegistry,
  JsonObject,
  QueryFormData,
  SuperChart,
  ClientErrorObject,
  getClientErrorObject,
  getSemanticSelectionSources,
  isChartCustomization,
  isGrainOnlyExtraFormData,
  stringifyWithBigInt,
} from '@superset-ui/core';
import { styled, SupersetTheme } from '@apache-superset/core/theme';
import { useTheme } from '@emotion/react';
import { useDispatch, useSelector } from 'react-redux';
import type { AppDispatch } from 'src/views/store';
import { shallowEqual } from 'src/utils/shallowEqual';
import { isEqual, isEqualWith, omit } from 'lodash-es';
import { requestChartDataResolved } from 'src/components/Chart/chartAction';
import { ErrorAlert, ErrorMessageWithStackTrace } from 'src/components';
import { Loading, Constants, Flex, Button } from '@superset-ui/core/components';
import { useAsyncModeOverride } from 'src/utils/asyncMode';
import { FilterBarOrientation, RootState } from 'src/dashboard/types';
import {
  onFiltersRefreshSuccess,
  setDirectPathToChild,
  setHiddenFilterStaleDefault,
} from 'src/dashboard/actions/dashboardState';
import { fetchDatasourceMetadata } from 'src/dashboard/actions/datasources';
import {
  setHoveredChartCustomization,
  unsetHoveredChartCustomization,
} from 'src/dashboard/actions/nativeFilters';
import { RESPONSIVE_WIDTH } from 'src/filters/components/common';
import isSemanticRange from 'src/filters/components/Range/isSemanticRange';
import { getSelectExtraFormData } from 'src/filters/utils';
import { isAutoSelectSingleValueEnabled } from 'src/filters/components/Select/autoSelect';
import { dispatchHoverAction, dispatchFocusAction } from './utils';
import { FilterControlProps } from './types';
import {
  getFormData,
  FILTERS_WITH_ADHOC_FILTERS,
  isSelectionFreeGrainControlMask,
  limitsUnavailableMessage,
  withNativeFilterProvenance,
} from '../../utils';
import {
  limitFailureMessage,
  useFilterTimeRangeLimits,
  useOptionQueryHeld,
  useServerMarks,
  useTimeRangeLimitsMode,
} from '../utils';
import { useFilterDependencies, useTransitiveParentIds } from './state';
import {
  isFilterHidden,
  isHiddenNativeFiltersEnabled,
} from '../../hiddenFilters';
import { getStaleDefaultValues } from '../../hiddenFilterUtils';
import { useFilterOutlined } from '../useFilterOutlined';
import {
  clearNativeFilterLoadError,
  markNativeFilterLoadError,
} from 'src/dashboard/util/nativeFilterLoadErrors';

const HEIGHT = 32;

// Overrides superset-ui height with min-height
const StyledDiv = styled.div<{
  orientation: FilterBarOrientation;
  overflow: boolean;
}>`
  padding-bottom: ${({ theme, orientation, overflow }) =>
    orientation === FilterBarOrientation.Horizontal && !overflow
      ? 0
      : (theme?.sizeUnit ?? 4)}px;

  & > div {
    height: auto !important;
    min-height: ${HEIGHT}px;
  }
`;

const ReselectActionButton = styled(Button)`
  max-width: 100%;
  height: auto;
  min-height: ${({ theme }) => theme.controlHeight}px;
  padding-block: ${({ theme }) => theme.sizeUnit}px;
  white-space: normal;
`;

const queriesDataPlaceholder = [{ data: [{}] }];

// `url_params` is noise for the purposes of "is this the same request": it
// carries whatever the address bar happens to hold.
const requestFormDataCustomizer = (
  objValue: Partial<QueryFormData>,
  othValue: Partial<QueryFormData>,
  key: string,
) => (key === 'url_params' ? true : undefined);

/**
 * Resolve the granularity_sqla a filter should send. A filter's own
 * granularity_sqla always wins. Otherwise, when a Date Range parent filter is
 * cascading a time_range down, fall back to the datasource's main_dttm_col so
 * the temporal WHERE clause can be applied.
 */
export const resolveGranularitySqla = (
  granularitySqla: string | undefined,
  hasTimeRangeDependency: boolean,
  datasourceMainDttmCol: string | undefined,
): string | undefined =>
  granularitySqla ||
  (hasTimeRangeDependency ? datasourceMainDttmCol : undefined);

const useShouldFilterRefresh = () => {
  const isDashboardRefreshing = useSelector<RootState, boolean>(
    state => state.dashboardState.isRefreshing,
  );
  const isFilterRefreshing = useSelector<RootState, boolean>(
    state => state.dashboardState.isFiltersRefreshing,
  );

  // trigger filter requests only after charts requests were triggered
  return !isDashboardRefreshing && isFilterRefreshing;
};

export type FilterValueProps = FilterControlProps;

// A value the plugin will turn into clauses. Cleared states (undefined, null,
// empty arrays, blank strings, a range of two nulls) produce an empty
// extraFormData, so they must not be mistaken for a selection whose clauses
// are still pending. [null] in a select is a selected NULL, not a cleared
// value.
const hasSelection = (value: unknown, filterType?: string): boolean => {
  if (value === undefined || value === null) {
    return false;
  }
  if (Array.isArray(value)) {
    if (value.length === 0) {
      return false;
    }
    return filterType !== 'filter_range' || value.some(v => v !== null);
  }
  return typeof value !== 'string' || value.trim() !== '';
};

// Provenance is stamped onto every semantic-view mask, cleared ones included,
// so it does not count as a clause.
const hasClauses = (extraFormData: ExtraFormData = {}): boolean =>
  Object.entries(extraFormData).some(
    ([key, value]) =>
      key !== 'semantic_selection_sources' && value !== undefined,
  );

// How long a dependent filter waits for a parent with a selection to publish
// its clauses. A mounted plugin does so within one render; a parent that
// never mounts (stale saved state, failed options query) never will, so the
// child falls back to fetching with the clauses it has.
const PARENT_CLAUSES_WAIT_MS = 1000;

const FilterValue: FC<FilterValueProps> = ({
  dataMaskSelected,
  filter,
  onFilterSelectionChange,
  inView = true,
  showOverflow,
  parentRef,
  setFilterActive,
  orientation = FilterBarOrientation.Vertical,
  overflow = false,
  validateStatus,
  clearAllTrigger,
  onClearAllComplete,
  cascadeReinitTrigger,
  onCascadeReinitComplete,
}) => {
  const theme = useTheme() as SupersetTheme;
  const { id, targets, filterType } = filter;
  const isCustomization = isChartCustomization(filter);
  const adhocFilters = isCustomization ? undefined : filter.adhoc_filters;
  const timeRange = isCustomization ? undefined : filter.time_range;
  const granularitySqla = isCustomization ? undefined : filter.granularity_sqla;
  const metadata = getChartMetadataRegistry().get(filterType);
  const dependencies = useFilterDependencies(id, dataMaskSelected);
  const transitiveParentIds = useTransitiveParentIds(id);
  const shouldRefresh = useShouldFilterRefresh();
  // A dashboard refresh passes its own `force` on to the filters, so an
  // auto-refresh in fetch mode reads filter options from the cache like the
  // charts do.
  const isFilterRefreshForced = useSelector<RootState, boolean>(
    state => state.dashboardState.isFiltersRefreshForced ?? true,
  );

  // Derive only what the parent gate needs per filter to avoid re-renders
  // when unrelated filter config fields change.
  const parentDefaultToFirstItem = useSelector(
    (state: RootState) =>
      Object.fromEntries(
        Object.entries(state.nativeFilters?.filters ?? {}).map(([fId, f]) => [
          fId,
          Boolean(f.controlValues?.defaultToFirstItem),
        ]),
      ),
    shallowEqual,
  );
  const parentAutoSelect = useSelector(
    (state: RootState) =>
      Object.fromEntries(
        Object.entries(state.nativeFilters?.filters ?? {}).map(([fId, f]) => [
          fId,
          isAutoSelectSingleValueEnabled(f.filterType, f.controlValues),
        ]),
      ),
    shallowEqual,
  );
  const parentFilterTypes = useSelector(
    (state: RootState) =>
      Object.fromEntries(
        Object.entries(state.nativeFilters?.filters ?? {}).map(([fId, f]) => [
          fId,
          f.filterType,
        ]),
      ),
    shallowEqual,
  );

  const behaviors = useMemo(
    () => [
      isCustomization ? Behavior.ChartCustomization : Behavior.NativeFilter,
    ],
    [isCustomization],
  );
  const [state, setState] = useState<ChartDataResponseResult[]>([]);
  // The request inputs the rows in `state` were fetched for.
  const [loadedFor, setLoadedFor] = useState<{
    formData: Partial<QueryFormData>;
    ownState: JsonObject;
  }>();
  const hasDeps = Boolean(filter.cascadeParentIds?.length);
  const [hasDepsFilterValue, setHasDepsFilterValue] = useState(hasDeps);
  const dashboardId = useSelector<RootState, number>(
    state => state.dashboardInfo.id,
  );
  // Per-dashboard async override so filter requests honor the same policy
  // (force on/off) as the dashboard's charts.
  const asyncModeOverride = useAsyncModeOverride();

  const requestTimeout = useSelector<RootState, number>(
    state => (state.common?.conf.SUPERSET_WEBSERVER_TIMEOUT ?? 0) * 1000,
  );
  const [retryRequested, setRetryRequested] = useState(false);
  const [error, setError] = useState<ClientErrorObject>();
  const [isNetworkError, setIsNetworkError] = useState(false);
  const [formData, setFormData] = useState<Partial<QueryFormData>>({
    inView: false,
  });
  const [ownState, setOwnState] = useState<JsonObject>({});
  const isRequiredFirst =
    'requiredFirst' in filter &&
    filter.requiredFirst === true &&
    filter.filterType !== 'filter_time';
  // Automatic ancestors must settle even if their own control is offscreen;
  // otherwise a visible descendant can wait forever for their initial value.
  const initializesDescendants = useSelector(
    (state: RootState) =>
      (isAutoSelectSingleValueEnabled(
        filter.filterType,
        filter.controlValues,
      ) ||
        !!filter.controlValues?.defaultToFirstItem) &&
      Object.values(state.nativeFilters?.filters ?? {}).some(candidate =>
        candidate.cascadeParentIds?.includes(id),
      ),
  );
  // A saved value whose clauses were never computed (a defaultDataMask or
  // restored state without extraFormData) loads even when off-screen, so the
  // plugin mounts and emits the clauses dependent filters wait for.
  const awaitsOwnClauses =
    !isCustomization &&
    hasSelection(filter.dataMask?.filterState?.value, filter.filterType) &&
    !hasClauses(filter.dataMask?.extraFormData);
  const [inViewFirstTime, setInViewFirstTime] = useState(
    inView || isRequiredFirst || initializesDescendants || awaitsOwnClauses,
  );
  const [parentClausesWaitExpired, setParentClausesWaitExpired] =
    useState(false);
  const inputRef = useRef<HTMLInputElement>(null);
  const [target] = targets || [];
  const {
    datasetId,
    datasourceType,
    semantic_selection_version,
    column = {},
  }: Partial<{
    datasetId: number;
    datasourceType: DatasourceType;
    semantic_selection_version?: string;
    column: { name?: string };
  }> = target || {};
  const groupby = column?.name;
  const hasDataSource = !!datasetId;
  const [isLoading, setIsLoading] = useState<boolean>(hasDataSource);
  const [isRefreshing, setIsRefreshing] = useState(false);
  const dispatch = useDispatch<AppDispatch>();

  // When a Date Range parent filter is active and the filter has no
  // granularity_sqla of its own, the request needs one to apply the temporal
  // WHERE clause. Fall back to the dataset's main_dttm_col from the Redux
  // datasource cache.
  //
  // The dashboard datasets API (/api/v1/dashboard/:id/datasets) only returns
  // datasets used by chart slices, so native-filter-only datasets are never
  // in state.datasources. Fetch their metadata when the fallback is needed
  // and it is not already cached.
  const hasTimeRangeDependency = Boolean(dependencies.time_range);
  const tableDatasourceKey =
    datasetId != null &&
    (datasourceType === undefined || datasourceType === DatasourceType.Table)
      ? `${datasetId}__${DatasourceType.Table}`
      : undefined;
  const datasourceMainDttmCol = useSelector<RootState, string | undefined>(
    state =>
      tableDatasourceKey
        ? state.datasources?.[tableDatasourceKey]?.main_dttm_col
        : undefined,
  );
  const isDatasourceCached = useSelector<RootState, boolean>(state =>
    tableDatasourceKey ? !!state.datasources?.[tableDatasourceKey] : false,
  );
  const needsDatasourceMetadata =
    !!tableDatasourceKey &&
    !granularitySqla &&
    hasTimeRangeDependency &&
    !isDatasourceCached;

  useEffect(() => {
    if (!needsDatasourceMetadata || !tableDatasourceKey) {
      return;
    }
    // Best-effort prime of the datasource cache for the granularity_sqla
    // fallback. A failure here is non-fatal (the filter still works, just
    // without the time-range cascade fallback), so catch both synchronous
    // throws and rejections instead of letting them escape the effect.
    Promise.resolve()
      .then(() => dispatch(fetchDatasourceMetadata(tableDatasourceKey)))
      .catch(error =>
        logging.warn('Failed to fetch filter datasource metadata', error),
      );
  }, [needsDatasourceMetadata, tableDatasourceKey, dispatch]);

  const { outlinedFilterId, lastUpdated } = useFilterOutlined();
  const isTimeRangeFilter = filterType === 'filter_time';
  const limitsMode = useTimeRangeLimitsMode();
  const canHoldRequest =
    isFeatureEnabled(FeatureFlag.TimeRangeLimits) &&
    !isCustomization &&
    FILTERS_WITH_ADHOC_FILTERS.includes(filterType);
  const timeRangeLimits = useFilterTimeRangeLimits(
    filterType,
    isCustomization ? undefined : filter.chartsInScope,
  );
  const limitsLoading =
    limitsMode === 'loading' && isTimeRangeFilter && !timeRangeLimits;
  const serverMark = useServerMarks()[id];
  const held =
    useOptionQueryHeld() &&
    !isCustomization &&
    FILTERS_WITH_ADHOC_FILTERS.includes(filterType);
  const requestRef = useRef<AbortController | null>(null);

  const handleFilterLoadFinish = useCallback(() => {
    requestRef.current = null;
    setIsRefreshing(false);
    setIsLoading(false);
    if (shouldRefresh) {
      dispatch(onFiltersRefreshSuccess());
    }
  }, [dispatch, shouldRefresh]);

  useEffect(() => {
    setHasDepsFilterValue(hasDeps);
  }, [hasDeps]);

  useEffect(() => {
    if (
      !inViewFirstTime &&
      (inView || isRequiredFirst || initializesDescendants || awaitsOwnClauses)
    ) {
      setInViewFirstTime(true);
    }
  }, [
    inView,
    inViewFirstTime,
    setInViewFirstTime,
    isRequiredFirst,
    initializesDescendants,
    awaitsOwnClauses,
  ]);

  // A filter whose query failed shows an error instead of its control, so
  // its value is never applied. Record that while the error is shown, so the
  // embedded load tracker does not wait on this filter forever.
  useEffect(() => {
    if (!error || isCustomization) return undefined;
    markNativeFilterLoadError(id);
    return () => clearNativeFilterLoadError(id);
  }, [error, id, isCustomization]);

  // Block while a parent is still settling: a defaultToFirstItem parent that
  // hasn't auto-selected yet, an auto-select parent that hasn't evaluated its
  // (re-scoped) options yet, or a parent that has a selection but no clauses
  // yet. Plugins emit their reducer's initial mask (the saved value with empty
  // extraFormData) on mount before computing the clauses. Fetching in either
  // window scopes the options by nothing, and a defaultToFirstItem child then
  // seeds a value the parent's selection never allowed. That seed is a
  // first-initialization dispatch, so later re-scoped responses never correct
  // it.
  const hasPendingParent = useMemo(
    () =>
      transitiveParentIds.some(pId => {
        const parentMask = dataMaskSelected?.[pId];
        const value = parentMask?.filterState?.value;
        if (
          value === undefined &&
          (parentDefaultToFirstItem[pId] ||
            (parentAutoSelect[pId] &&
              (!!parentMask?.filterState?.autoSelectPending ||
                !parentMask?.filterState?.autoSelectEvaluated)))
        ) {
          return true;
        }
        return (
          !parentClausesWaitExpired &&
          hasSelection(value, parentFilterTypes[pId]) &&
          !hasClauses(parentMask?.extraFormData)
        );
      }),
    [
      transitiveParentIds,
      dataMaskSelected,
      parentDefaultToFirstItem,
      parentAutoSelect,
      parentFilterTypes,
      parentClausesWaitExpired,
    ],
  );

  useEffect(() => {
    if (!hasPendingParent || parentClausesWaitExpired) {
      return undefined;
    }
    const timer = setTimeout(
      () => setParentClausesWaitExpired(true),
      PARENT_CLAUSES_WAIT_MS,
    );
    return () => clearTimeout(timer);
  }, [hasPendingParent, parentClausesWaitExpired]);

  const setDataMask = useCallback(
    (dataMask: DataMask) =>
      onFilterSelectionChange(
        filter,
        withNativeFilterProvenance(dataMask, filter.filterType, {
          datasetId,
          datasourceType,
          semantic_selection_version,
        }),
      ),
    [
      filter,
      onFilterSelectionChange,
      datasetId,
      datasourceType,
      semantic_selection_version,
    ],
  );

  // Everything the filter's query is built from, in one place. The fetch below
  // issues a request for exactly this, and `loadedFor` records exactly this
  // when the response lands -- so "are the rows on hand the ones these inputs
  // ask for" is a single comparison rather than a guess at which fields
  // matter.
  const requestInputs = useMemo(
    () => ({
      formData: {
        ...getFormData({
          ...filter,
          datasetId,
          datasourceType,
          semantic_selection_version,
          dependencies,
          groupby,
          adhoc_filters: adhocFilters,
          time_range: timeRange,
          granularity_sqla: resolveGranularitySqla(
            granularitySqla,
            hasTimeRangeDependency,
            datasourceMainDttmCol,
          ),
          dashboardId,
        }),
        ...(timeRangeLimits && { timeRangeLimits }),
      },
      ownState: filter.dataMask?.ownState || {},
    }),
    [
      adhocFilters,
      dashboardId,
      datasetId,
      datasourceMainDttmCol,
      datasourceType,
      dependencies,
      filter,
      granularitySqla,
      groupby,
      hasTimeRangeDependency,
      semantic_selection_version,
      timeRange,
      timeRangeLimits,
    ],
  );

  const { formData: newFormData, ownState: filterOwnState } = requestInputs;
  const optionsScope = stringifyWithBigInt([
    omit(newFormData, 'url_params'),
    filterOwnState,
  ]);
  const selectionRef = useRef({
    setDataMask,
    filterState: filter.dataMask?.filterState,
  });
  selectionRef.current = {
    setDataMask,
    filterState: filter.dataMask?.filterState,
  };
  const optionsScopeRef = useRef(optionsScope);
  optionsScopeRef.current = optionsScope;

  // Set when a failed request settled the required-first filter on null.
  const settledOnErrorRef = useRef(false);

  const retryFilter = useCallback(() => {
    setError(undefined);
    setIsLoading(true);
    setRetryRequested(true);
  }, []);

  useEffect(() => {
    if (!inViewFirstTime) {
      return;
    }
    if (held) {
      if (shouldRefresh) {
        dispatch(onFiltersRefreshSuccess());
      }
      return;
    }
    if (transitiveParentIds.length) {
      // Prevent unnecessary backend requests by validating ancestor filter
      // selections first. We walk the full transitive ancestor chain (not just
      // direct parents) so the counts line up with `dependencies`, which is
      // itself built from the transitive chain by `useFilterDependencies`.

      if (hasPendingParent) {
        return;
      }

      let selectedParentFilterValueCounts = 0;
      let isTimeRangeSelected = false;
      transitiveParentIds.forEach(pId => {
        const extraFormData = dataMaskSelected?.[pId]?.extraFormData;
        if (extraFormData?.filters?.length) {
          selectedParentFilterValueCounts += extraFormData.filters.length;
        }
        if (extraFormData?.time_range) {
          isTimeRangeSelected = true;
        }
      });

      // check if all ancestor filters with defaults have a value selected

      const depsCount = dependencies.filters?.length ?? 0;
      const hasTimeRangeDeps = Boolean(dependencies?.time_range);

      if (
        selectedParentFilterValueCounts !== depsCount ||
        (hasTimeRangeDeps && !isTimeRangeSelected)
      ) {
        // child filter should not request backend until it
        // has all the required information from ancestor filters
        return;
      }
      setHasDepsFilterValue(false);
    }

    if (
      !isRefreshing &&
      (!isEqualWith(formData, newFormData, requestFormDataCustomizer) ||
        !isEqual(ownState, filterOwnState) ||
        shouldRefresh ||
        retryRequested)
    ) {
      setFormData(newFormData);
      setOwnState(filterOwnState);
      if (!hasDataSource) {
        return;
      }
      setIsRefreshing(true);
      setError(undefined);
      setRetryRequested(false);
      const controller = canHoldRequest ? new AbortController() : null;
      requestRef.current = controller;
      const requestedScope = optionsScope;
      const query = isSemanticRange(newFormData)
        ? Promise.resolve(queriesDataPlaceholder)
        : requestChartDataResolved(
            {
              formData: newFormData,
              force: shouldRefresh && isFilterRefreshForced,
              ownState: filterOwnState,
              requestParams: {
                async_mode_override: asyncModeOverride,
                timeout: requestTimeout,
                ...(controller && { signal: controller.signal }),
              },
            },
            ...(controller ? [controller.signal] : []),
          );
      query
        .then(queriesResponse => {
          if (controller?.signal.aborted) {
            return;
          }
          if (requestedScope !== optionsScopeRef.current) {
            handleFilterLoadFinish();
            return;
          }
          setState(queriesResponse as ChartDataResponseResult[]);
          // Recorded with the rows, and only on success: a request that failed
          // leaves the previous scope's rows in place, and nothing downstream
          // may mistake those for the current ones.
          setLoadedFor({ formData: newFormData, ownState: filterOwnState });
          setError(undefined);
          // The options loaded: unset the null a failed request settled on, so
          // the first value is picked however the reload came about.
          const selection = selectionRef.current;
          if (
            settledOnErrorRef.current &&
            selection.filterState?.value === null
          ) {
            selection.setDataMask({
              extraFormData: {},
              filterState: { ...selection.filterState, value: undefined },
            });
          }
          settledOnErrorRef.current = false;
          handleFilterLoadFinish();
        })
        .catch((error: Response) => {
          if (controller?.signal.aborted) {
            return;
          }
          getClientErrorObject(error).then(clientErrorObject => {
            if (controller?.signal.aborted) {
              return;
            }
            if (requestedScope !== optionsScopeRef.current) {
              handleFilterLoadFinish();
              return;
            }
            const currentFilterState = selectionRef.current.filterState;
            if (
              isAutoSelectSingleValueEnabled(
                filter.filterType,
                filter.controlValues,
              ) &&
              (currentFilterState?.autoSelectPending ||
                (currentFilterState?.value === undefined &&
                  !currentFilterState?.autoSelectEvaluated))
            ) {
              selectionRef.current.setDataMask({
                extraFormData: getSelectExtraFormData(
                  groupby ?? '',
                  null,
                  !!filter.controlValues?.enableEmptyFilter,
                ),
                filterState: {
                  ...currentFilterState,
                  value: null,
                  autoSelected: undefined,
                  autoSelectPending: undefined,
                  autoSelectEvaluated: true,
                },
              });
            } else if (
              isRequiredFirst &&
              currentFilterState?.value === undefined
            ) {
              // The dashboard renders only once every required-first filter has
              // a value, and no first value can come from a failed query.
              // Settle on null, as when the query returns no rows.
              settledOnErrorRef.current = true;
              selectionRef.current.setDataMask({
                extraFormData: getSelectExtraFormData(
                  groupby ?? '',
                  null,
                  !!filter.controlValues?.enableEmptyFilter &&
                    !filter.controlValues?.inverseSelection,
                ),
                filterState: { ...currentFilterState, value: null },
              });
            }
            // Raw error details stay in devtools; they are not rendered.
            logging.warn('Failed to load filter values', clientErrorObject);
            // `fetch` rejects with a TypeError (in every browser) only when no
            // response was received; anything else was reported by the server.
            setIsNetworkError(
              error instanceof TypeError &&
                !clientErrorObject.status &&
                !clientErrorObject.errors?.length,
            );
            setError(clientErrorObject);
            handleFilterLoadFinish();
          });
        });
    }
  }, [
    inViewFirstTime,
    requestInputs,
    canHoldRequest,
    held,
    dependencies,
    handleFilterLoadFinish,
    hasDataSource,
    isRefreshing,
    shouldRefresh,
    isFilterRefreshForced,
    dataMaskSelected,
    setHasDepsFilterValue,
    hasPendingParent,
    transitiveParentIds,
    parentDefaultToFirstItem,
    datasourceMainDttmCol,
    asyncModeOverride,
    requestTimeout,
    retryRequested,
    optionsScope,
    newFormData,
    filterOwnState,
  ]);

  useEffect(() => {
    if (!held) {
      return;
    }
    const hadNoData = !!requestRef.current || !!error;
    if (requestRef.current) {
      requestRef.current.abort();
      requestRef.current = null;
    }
    if (hadNoData) {
      setFormData({ inView: false });
    }
    setIsRefreshing(false);
    if (hadNoData) {
      setIsLoading(true);
    }
    setError(undefined);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [held]);

  useEffect(() => {
    if (outlinedFilterId && outlinedFilterId === filter.id) {
      setTimeout(
        () => {
          inputRef?.current?.focus();
        },
        overflow ? Constants.FAST_DEBOUNCE : 0,
      );
    }
  }, [inputRef, outlinedFilterId, lastUpdated, filter.id, overflow]);

  const setFocusedFilter = useCallback(() => {
    if (isCustomization) {
      return;
    }
    if (outlinedFilterId !== id) {
      dispatchFocusAction(dispatch, id);
    }
  }, [dispatch, id, outlinedFilterId, isCustomization]);

  const unsetFocusedFilter = useCallback(() => {
    if (isCustomization) {
      return;
    }
    dispatchFocusAction(dispatch);
    if (outlinedFilterId === id) {
      dispatch(setDirectPathToChild([]));
    }
  }, [dispatch, id, outlinedFilterId, isCustomization]);

  const setHoveredFilter = useCallback(() => {
    if (isCustomization) {
      dispatch(setHoveredChartCustomization(id));
    } else {
      dispatchHoverAction(dispatch, id);
    }
  }, [dispatch, id, isCustomization]);

  const unsetHoveredFilter = useCallback(() => {
    if (isCustomization) {
      dispatch(unsetHoveredChartCustomization());
    } else {
      dispatchHoverAction(dispatch);
    }
  }, [dispatch, isCustomization]);

  // A filter re-initializing after a parent change must not resolve its
  // default against rows fetched for anything other than what it is being
  // asked about now, so the latch is held back until the rows on hand came
  // from a request for the current inputs -- all of them, not a chosen field:
  // the parent's clauses, but also an active server-side search, a time range,
  // a forced refresh. A request still in flight has not landed, and one that
  // failed never will, so both leave this closed, and the cleared value the
  // cascade staged is what the filter shows until it opens.
  const dataMatchesRequest =
    !hasDataSource ||
    (!!loadedFor &&
      isEqualWith(
        loadedFor.formData,
        requestInputs.formData,
        requestFormDataCustomizer,
      ) &&
      isEqual(loadedFor.ownState, requestInputs.ownState));
  // Matching the current inputs is not enough on its own, because a search is
  // one of them: a searched request only returns what the search matched, so a
  // default judged against its rows can be ruled out by what the user typed
  // rather than by what the parent now allows. A search entered while these
  // options reload would do exactly that. Re-initializing publishes an empty
  // search, so a response to a request without one is always on its way, and
  // the latch waits for that one.
  const loadedWithoutSearch = !loadedFor?.ownState?.search;
  // Carries the round through rather than collapsing it to a boolean, so a
  // plugin keys its work on which re-initialization it is answering.
  const resolvedCascadeReinitTrigger =
    cascadeReinitTrigger && dataMatchesRequest && loadedWithoutSearch
      ? cascadeReinitTrigger
      : undefined;

  const hooks = useMemo(
    () => ({
      setDataMask,
      setHoveredFilter,
      unsetHoveredFilter,
      setFocusedFilter,
      unsetFocusedFilter,
      setFilterActive,
      clearAllTrigger: clearAllTrigger === true,
      restoredDataMask:
        typeof clearAllTrigger === 'object' ? clearAllTrigger : undefined,
      onClearAllComplete,
      cascadeReinitPending: cascadeReinitTrigger,
      cascadeReinitTrigger: resolvedCascadeReinitTrigger,
      onCascadeReinitComplete,
    }),
    [
      setDataMask,
      setFilterActive,
      setHoveredFilter,
      unsetHoveredFilter,
      setFocusedFilter,
      unsetFocusedFilter,
      clearAllTrigger,
      onClearAllComplete,
      cascadeReinitTrigger,
      resolvedCascadeReinitTrigger,
      onCascadeReinitComplete,
    ],
  );

  // Editors are warned when a hidden filter's saved default is no longer among
  // its options: viewers would see no data. Reuses the options this filter
  // already loaded.
  const isHiddenSelect =
    !isCustomization &&
    filterType === 'filter_select' &&
    isFilterHidden(filter);
  const staleDefaults = useMemo(
    () =>
      isHiddenSelect && loadedFor
        ? getStaleDefaultValues({
            filterType,
            defaultValue: filter.defaultDataMask?.filterState?.value,
            data: state[0]?.data,
            column: groupby,
            rowLimit: loadedFor.formData.row_limit,
            operatorType: (loadedFor.formData as JsonObject).operatorType,
            hasParentFilters: hasDeps,
            defaultToFirstItem: !!filter.controlValues?.defaultToFirstItem,
          })
        : undefined,
    [
      isHiddenSelect,
      loadedFor,
      state,
      filterType,
      filter.defaultDataMask?.filterState?.value,
      filter.controlValues?.defaultToFirstItem,
      groupby,
      hasDeps,
    ],
  );
  const staleDefaultsKey = staleDefaults?.join('\u0000');
  useEffect(() => {
    if (!isHiddenSelect) {
      if (isHiddenNativeFiltersEnabled()) {
        dispatch(setHiddenFilterStaleDefault(id, []));
      }
    } else if (staleDefaults) {
      dispatch(setHiddenFilterStaleDefault(id, staleDefaults));
    }
    // staleDefaultsKey stands in for the array identity.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dispatch, id, isHiddenSelect, staleDefaultsKey]);

  const filterState = useMemo(() => {
    const selected = filter.dataMask?.filterState;
    if (selected?.limitInvalid) {
      return { ...selected, validateStatus: 'error' as const };
    }
    // A failure the chart ranges check found, shown for the applied value
    // only: picking any other value clears it.
    if (serverMark && selected?.value === serverMark.value) {
      return {
        ...selected,
        validateStatus: 'error' as const,
        limitInvalid: true,
        validateMessage: limitFailureMessage(serverMark.failure),
      };
    }
    return { ...selected, validateStatus };
  }, [filter.dataMask?.filterState, serverMark, validateStatus]);

  const displaySettings = useMemo(
    () => ({
      filterBarOrientation: orientation,
      isOverflowingFilterBar: overflow,
    }),
    [orientation, overflow],
  );

  if (held) {
    return (
      <ErrorAlert
        errorType={t('Cannot load filter')}
        message={limitsUnavailableMessage()}
        type="error"
        compact
      />
    );
  }

  const selectionSources = getSemanticSelectionSources(
    filter.dataMask?.extraFormData,
  );
  const selectedValue = filter.dataMask?.filterState?.value;
  const hasEmptyValue =
    selectedValue === undefined ||
    selectedValue === null ||
    (Array.isArray(selectedValue) &&
      (selectedValue.length === 0 ||
        (filter.filterType === 'filter_range' &&
          selectedValue.length === 2 &&
          selectedValue.every(value => value === null))));
  // An empty display value must not hide stale provenance or member predicates.
  // In particular, [null] in a select is a selected NULL, not a cleared value.
  const hasSavedSelection =
    !hasEmptyValue ||
    selectionSources.length > 0 ||
    Object.values(filter.dataMask?.extraFormData ?? {}).some(
      value => value !== undefined,
    );
  const staleSelection =
    semantic_selection_version &&
    hasSavedSelection &&
    !isGrainOnlyExtraFormData(filter.dataMask?.extraFormData) &&
    !isSelectionFreeGrainControlMask(
      filter.filterType,
      filter.dataMask?.extraFormData,
    ) &&
    (selectionSources.length === 0 ||
      selectionSources.some(
        source =>
          source.datasource !== `${datasetId}__${datasourceType}` ||
          source.version !== semantic_selection_version,
      ));
  if (staleSelection) {
    return (
      <Alert
        type="warning"
        styles={{
          root: { flexWrap: 'wrap', rowGap: theme.sizeUnit * 2 },
          section: { flex: '1 1 0%', minWidth: 0 },
          actions: {
            marginInlineStart: 0,
            minWidth: 0,
            maxWidth: '100%',
            flexBasis: '100%',
            order: 1,
          },
        }}
        message={t('Reselect saved filter values')}
        description={t(
          'This saved filter state predates the member-ID format. Reset it and explicitly choose its values again.',
        )}
        action={
          <ReselectActionButton
            onClick={() =>
              setDataMask({ filterState: {}, ownState: {}, extraFormData: {} })
            }
          >
            {t('Reset and reselect values')}
          </ReselectActionButton>
        }
      />
    );
  }

  if (error) {
    // Errors without a registered `error_type` are rendered by the fallback.
    // Server error text can expose database internals, so it is not shown.
    return (
      <Flex vertical align="flex-start" gap="small">
        <ErrorMessageWithStackTrace
          error={error.errors?.[0]}
          compact
          fallback={
            <ErrorAlert
              errorType={
                isNetworkError ? t('Network error') : t('Cannot load filter')
              }
              message={
                isNetworkError
                  ? t('Network error while attempting to fetch resource')
                  : t('Sorry, something went wrong. Try again later.')
              }
              type="error"
              compact
            />
          }
        />
        <Button buttonStyle="link" onClick={retryFilter}>
          {t('Retry filter')}
        </Button>
      </Flex>
    );
  }

  return (
    <StyledDiv
      data-test="form-item-value"
      orientation={orientation}
      overflow={overflow}
      aria-busy={limitsLoading || undefined}
    >
      {isLoading || limitsLoading ? (
        <Flex align="center">
          <Loading position="inline" size="s" muted />
          {hasDepsFilterValue && !limitsLoading
            ? t('Awaiting filter selection')
            : t('Loading filter values')}
        </Flex>
      ) : (
        <SuperChart
          height={HEIGHT}
          width={RESPONSIVE_WIDTH}
          showOverflow={showOverflow}
          formData={formData}
          displaySettings={displaySettings}
          parentRef={parentRef}
          inputRef={inputRef}
          // For charts that don't have datasource we need workaround for empty placeholder
          queriesData={hasDataSource ? state : queriesDataPlaceholder}
          chartType={filterType}
          behaviors={behaviors}
          filterState={filterState}
          ownState={filter.dataMask?.ownState}
          enableNoResults={metadata?.enableNoResults}
          isRefreshing={isRefreshing}
          hooks={hooks}
          theme={theme}
        />
      )}
    </StyledDiv>
  );
};
export default memo(FilterValue);
