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

/* eslint-disable no-param-reassign */
import {
  FC,
  memo,
  useEffect,
  useState,
  useCallback,
  useRef,
  useMemo,
} from 'react';

import { useSelector } from 'react-redux';
import {
  DataMaskStateWithId,
  DataMaskWithId,
  Filter,
  Divider,
  DataMask,
  isNativeFilter,
  isFilterDivider,
  usePrevious,
  NativeFilterTarget,
  ChartCustomization,
  ChartCustomizationDivider,
  NO_TIME_RANGE,
  stringifyWithBigInt,
} from '@superset-ui/core';
import { styled } from '@apache-superset/core/theme';
import { Constants } from '@superset-ui/core/components';
import { useHistory } from 'react-router-dom';
import { updateDataMask, removeDataMask } from 'src/dataMask/actions';
import {
  saveChartCustomization,
  clearAllPendingChartCustomizations,
  clearAllChartCustomizationsFromMetadata,
} from 'src/dashboard/actions/chartCustomizationActions';

import { useImmer } from 'use-immer';
import { produce } from 'immer';
import { isEmpty, isEqual, debounce } from 'lodash-es';
import { getInitialDataMask } from 'src/dataMask/reducer';
import { URL_PARAMS } from 'src/constants';
import { setReadableSearchParam } from 'src/dashboard/util/tabUrlNames';
import { applicationRoot } from 'src/utils/getBootstrapData';
import { getUrlParam } from 'src/utils/urlUtils';
import { useTabId } from 'src/hooks/useTabId';
import { useAppDispatch, useAppSelector } from 'src/views/store';
import { logEvent } from 'src/logger/actions';
import {
  LOG_ACTIONS_CHANGE_DASHBOARD_FILTER,
  LOG_ACTIONS_NATIVE_FILTER_AUTO_SELECTED,
  LOG_ACTIONS_NATIVE_FILTER_AUTO_SELECT_CLEARED,
} from 'src/logger/LogUtils';
import { isAutoSelectSingleValueEnabled } from 'src/filters/components/Select/autoSelect';
import { FilterBarOrientation, RootState } from 'src/dashboard/types';
import { UserWithPermissionsAndRoles } from 'src/types/bootstrapTypes';
import {
  isFilterKeyPublishHeld,
  isProtectedFilterKey,
  releaseFilterKeyPublish,
} from 'src/dashboard/util/sharedFilterStateHold';
import { setTimeRangeUserApply } from 'src/dashboard/actions/timeRangeLimits';
import {
  LIMITS_ALERT_TEXT_ID,
  LIMITS_FAILED_TEXT_ID,
} from 'src/dashboard/components/DashboardBuilder/TimeRangeLimitsAlert';
import { isEmptyFilterValue } from 'src/dataMask/utils';
import { isChartCustomization } from '../FiltersConfigModal/utils';
import {
  clearedCustomizationTarget,
  getApplyState,
  getAppliedFilterLogPayload,
  getFiltersToApply,
  isRequiredFirst,
  selectTimeFiltersKeptOnClear,
  keepLimitFlags,
  stripLimitFlags,
  useServerMarks,
  useTimeRangeLimitsMode,
} from './utils';
import { extractLabel } from '../selectors';
import {
  getCascadeStagedState,
  getClearedValue,
  getFilterDisplayName,
  hasDefaultToResolve,
  isCascadeExempt,
  isHiddenSemanticCustomization,
  subscribeCascadeReinit,
  withNativeFilterProvenance,
} from '../utils';
import { FiltersBarProps } from './types';
import { resolveTransitiveChildIds } from '../dependencyGraph';
import {
  useAllAppliedDataMask,
  useFilters,
  useFilterUpdates,
  useInitialization,
} from './state';
import { createFilterKey, updateFilterKey } from './keyValue';
import ActionButtons from './ActionButtons';
import Horizontal from './Horizontal';
import Vertical from './Vertical';
import {
  TimeRangeDraftContext,
  useInvalidTimeRangeDrafts,
} from './timeRangeDraft';
import {
  useSelectFiltersInScope,
  useChartCustomizationConfiguration,
} from '../state';
import {
  useHiddenFiltersSummary,
  useViewerLockedFilterIds,
} from '../hiddenFilters';

// FilterBar is just being hidden as it must still
// render fully due to encapsulated logics
const HiddenFilterBar = styled.div`
  display: none;
`;

const EXCLUDED_URL_PARAMS: string[] = [
  URL_PARAMS.nativeFilters.name,
  URL_PARAMS.permalinkKey.name,
];

const EMPTY_DATA_MASK_RECORD: Record<string, DataMask> = {};

const publishDataMask = debounce(
  async (
    history,
    dashboardId,
    updateKey,
    dataMaskSelected: DataMaskStateWithId,
    tabId,
  ) => {
    if (isFilterKeyPublishHeld()) return;
    const { location } = history;
    const { search } = location;
    const previousParams = new URLSearchParams(search);
    const newParams = new URLSearchParams();
    let dataMaskKey: string | null;
    // Capture the raw, still-URL-encoded `f=` payload from the query string
    // directly. URLSearchParams decodes values (and turns `+` into space), which
    // would corrupt the Rison payload if we re-inserted it without re-encoding.
    const rawRisonMatch = search.match(/[?&]f=([^&]*)/);
    const rawRisonFilterValue = rawRisonMatch ? rawRisonMatch[1] : null;

    previousParams.forEach((value, key) => {
      if (!EXCLUDED_URL_PARAMS.includes(key) && key !== 'f') {
        newParams.append(key, value);
      }
    });

    const nativeFiltersCacheKey = getUrlParam(URL_PARAMS.nativeFiltersKey);
    const dataMask = stringifyWithBigInt(dataMaskSelected);

    // The key of a shared link whose state could not be loaded is never
    // updated in place; a new key is created so the link keeps its state.
    if (
      updateKey &&
      nativeFiltersCacheKey &&
      !isProtectedFilterKey(nativeFiltersCacheKey) &&
      (await updateFilterKey(
        dashboardId,
        dataMask,
        nativeFiltersCacheKey,
        tabId,
      ))
    ) {
      dataMaskKey = nativeFiltersCacheKey;
    } else {
      dataMaskKey = await createFilterKey(dashboardId, dataMask, tabId);
    }
    if (dataMaskKey) {
      newParams.set(URL_PARAMS.nativeFiltersKey.name, dataMaskKey);
    }

    // pathname could be updated somewhere else through window.history
    // keep react router history in sync with window history
    // replace params only when current page is a dashboard route under the
    // configured applicationRoot (e.g. `/dashboard/...` for root deploy,
    // `/superset/dashboard/...` for the legacy subdir deploy).
    // this prevents a race condition between updating filters and navigating to Explore
    if (window.location.pathname.startsWith(`${applicationRoot()}/dashboard`)) {
      // The history API is part of React router and understands that a basename may exist.
      // Internally it treats all paths as if they are relative to the root and appends
      // it when necessary. We strip any prefix so that history.replace adds it back and doesn't
      // double it up.
      const appRoot = applicationRoot();
      let replacementPathname = window.location.pathname;
      if (appRoot !== '/' && replacementPathname.startsWith(appRoot)) {
        replacementPathname = replacementPathname.substring(appRoot.length);
      }
      // the tabs may have changed while the filter key was being created
      // read from the address bar, which stays current even when the router
      // location is stale after a save
      const latestActiveTabs = new URLSearchParams(window.location.search).get(
        URL_PARAMS.activeTabs.name,
      );
      // Manually reconstruct the search string to preserve Rison filter encoding
      // and the readable separators of active_tabs
      let searchString = setReadableSearchParam(
        newParams.toString(),
        URL_PARAMS.activeTabs.name,
        latestActiveTabs,
      );
      if (rawRisonFilterValue) {
        const separator = searchString ? '&' : '';
        searchString = `${searchString}${separator}f=${rawRisonFilterValue}`;
      }

      history.replace({
        pathname: replacementPathname,
        search: searchString,
      });
    }
  },
  Constants.SLOW_DEBOUNCE,
);

const FilterBar: FC<FiltersBarProps> = ({
  orientation = FilterBarOrientation.Vertical,
  verticalConfig,
  hidden = false,
}) => {
  const history = useHistory();
  const dataMaskApplied: DataMaskStateWithId = useAllAppliedDataMask();

  const [dataMaskSelected, setDataMaskSelected] =
    useImmer<DataMaskStateWithId>(dataMaskApplied);
  const [pendingCustomizationDataMasks, setPendingCustomizationDataMasks] =
    useState<Record<string, DataMask>>(EMPTY_DATA_MASK_RECORD);
  const chartCustomizationValues = useChartCustomizationConfiguration();
  const visibleChartCustomizationValues = useMemo(
    () =>
      chartCustomizationValues.filter(
        item => !isHiddenSemanticCustomization(item),
      ),
    [chartCustomizationValues],
  );
  const hiddenCustomizationIds = useMemo(
    () =>
      new Set(
        chartCustomizationValues
          .filter(isHiddenSemanticCustomization)
          .map(item => item.id),
      ),
    [chartCustomizationValues],
  );
  const visibleDataMaskSelected = useMemo(
    () =>
      Object.fromEntries(
        Object.entries(dataMaskSelected).filter(
          ([id]) => !hiddenCustomizationIds.has(id),
        ),
      ) as DataMaskStateWithId,
    [dataMaskSelected, hiddenCustomizationIds],
  );
  const visibleDataMaskApplied = useMemo(
    () =>
      Object.fromEntries(
        Object.entries(dataMaskApplied).filter(
          ([id]) => !hiddenCustomizationIds.has(id),
        ),
      ) as DataMaskStateWithId,
    [dataMaskApplied, hiddenCustomizationIds],
  );
  const dispatch = useAppDispatch();
  const [updateKey, setUpdateKey] = useState(0);
  const tabId = useTabId();
  const filters = useFilters();
  const previousFilters = usePrevious(filters);
  const filterValues = useMemo(
    () => Object.values(filters) as (Filter | Divider)[],
    [filters],
  );
  const nativeFilterValues = useMemo(
    () => filterValues.filter(isNativeFilter),
    [filterValues],
  );
  const dashboardId = useSelector<any, number>(
    ({ dashboardInfo }) => dashboardInfo?.id,
  );
  const previousDashboardId = usePrevious(dashboardId);
  const canEdit = useSelector<RootState, boolean>(
    ({ dashboardInfo }) => dashboardInfo.dash_edit_perm,
  );
  const isManagedExternally = useAppSelector(({ dashboardInfo }) =>
    Boolean(dashboardInfo.is_managed_externally),
  );
  const user: UserWithPermissionsAndRoles = useSelector<
    RootState,
    UserWithPermissionsAndRoles
  >(state => state.user);

  const [filtersInScope] = useSelectFiltersInScope(nativeFilterValues);
  const limitsMode = useTimeRangeLimitsMode();
  const timeFiltersKeptOnClear = useSelector<RootState, string[]>(
    state => selectTimeFiltersKeptOnClear(state, nativeFilterValues),
    isEqual,
  );
  const serverMarks = useServerMarks();
  const invalidDrafts = useInvalidTimeRangeDrafts();
  const inScopeFilterIds = useMemo(
    () => new Set(filtersInScope.map(f => f.id)),
    [filtersInScope],
  );
  // Filters the viewer cannot see or change: Clear all, Reset to defaults and
  // the required-value check leave them alone.
  const viewerLockedFilterIds = useViewerLockedFilterIds();

  const hasOutOfScopeRequiredFilters = useMemo(
    () =>
      nativeFilterValues.some(
        filter =>
          !inScopeFilterIds.has(filter.id) &&
          !viewerLockedFilterIds.has(filter.id) &&
          !!filter.controlValues?.enableEmptyFilter,
      ),
    [nativeFilterValues, inScopeFilterIds, viewerLockedFilterIds],
  );

  const [clearAllTriggers, setClearAllTriggers] = useState<
    Record<string, boolean | DataMask>
  >({});
  // Descendants waiting to re-initialize against the options their parent's
  // new value scopes. Held here rather than inside the plugin, so it survives
  // the plugin unmounting -- an errored query, an orientation switch, or a
  // descendant whose tab is not open yet.
  // Counted, not flagged. A second parent change can arrive while a child is
  // still resolving the first, and a flag already set to true would hand the
  // plugin no change to act on -- leaving it to drop a search, and to resolve
  // its default, against whatever the previous round asked for.
  const [cascadeReinitTriggers, setCascadeReinitTriggers] = useState<
    Record<string, number>
  >({});
  const [initializedFilters, setInitializedFilters] = useState<Set<string>>(
    new Set(),
  );
  // Descendants whose selection a parent change has cleared since the last
  // Apply. Apply commits their cleared mask even when they are out of scope,
  // so a tab that is not visible never keeps a selection its parent no longer
  // allows.
  const cascadeClearedIdsRef = useRef<Set<string>>(new Set());
  // Plugin synchronization after Restore must wait for Apply.
  const restoredFilterIds = useRef(new Set<string>());
  // Descendants whose cleared (undefined) value was applied before their
  // re-scoped options loaded. The default they resolve to is applied as soon
  // as it arrives, so the control never shows a selection the charts are not
  // using.
  const awaitingReseedIdsRef = useRef<Set<string>>(new Set());
  const [hasClearedChartCustomizations, setHasClearedChartCustomizations] =
    useState(false);

  // Redux subscribers must be notified after commit, never inside a React
  // state updater, which React may evaluate while rendering FilterBar.
  const pendingSelectionActions = useRef<
    (ReturnType<typeof updateDataMask> | ReturnType<typeof logEvent>)[]
  >([]);
  useEffect(() => {
    const actions = pendingSelectionActions.current;
    pendingSelectionActions.current = [];
    actions.forEach(action => dispatch(action));
  }, [dataMaskSelected, dispatch]);

  const dataMaskSelectedRef = useRef(dataMaskSelected);
  dataMaskSelectedRef.current = dataMaskSelected;
  const handleFilterSelectionChange = useCallback(
    (
      filter: Pick<Filter, 'id'> & Partial<Filter>,
      dataMask: Partial<DataMask>,
    ) => {
      const next = produce(dataMaskSelectedRef.current, draft => {
        const appliedDataMask = dataMaskApplied[filter.id];
        const isFirstTimeInitialization = !initializedFilters.has(filter.id);
        const autoSelectEnabled = isAutoSelectSingleValueEnabled(
          filter.filterType,
          filter.controlValues,
        );
        const prevFilterState = draft[filter.id]?.filterState;
        const incomingValue = dataMask.filterState?.value;
        const hasIncomingExtraFormData =
          !!dataMask.extraFormData &&
          Object.keys(dataMask.extraFormData).length > 0;
        // An auto-select filter whose parent changed settles once its
        // re-scoped options load, either on its only option or on null.
        const wasAwaitingAutoSelect =
          autoSelectEnabled && !!prevFilterState?.autoSelectPending;

        // A cascade-cleared filter whose cleared value was applied before its
        // new options loaded commits the default it resolves to, instead of
        // waiting for a second Apply.
        const isAwaitingReseed = awaitingReseedIdsRef.current.has(filter.id);
        // Likewise an auto-select filter whose pending state was applied
        // (Apply clicked before it settled, or restored from the URL) commits
        // the value it settles on, including a cleared one.
        const resolvesAppliedAutoSelect =
          autoSelectEnabled &&
          !!appliedDataMask?.filterState?.autoSelectPending &&
          appliedDataMask.filterState.value === undefined &&
          incomingValue !== undefined;
        const appliedIsStillStaged = isEmptyFilterValue(
          appliedDataMask?.filterState?.value,
          filter.filterType,
        );
        const resolvesAppliedReseed =
          resolvesAppliedAutoSelect ||
          (isAwaitingReseed &&
            appliedIsStillStaged &&
            !isEmptyFilterValue(incomingValue, filter.filterType) &&
            hasIncomingExtraFormData);
        if (
          resolvesAppliedReseed ||
          (isAwaitingReseed && !appliedIsStillStaged)
        ) {
          awaitingReseedIdsRef.current.delete(filter.id);
        }

        // An auto-select pick made while the dashboard loads is applied like
        // a default value. A pick that follows a parent change is staged with
        // the parent's change and applied by Apply.
        const isAutoSelectedOnLoad =
          !!dataMask.filterState?.autoSelected &&
          incomingValue !== undefined &&
          hasIncomingExtraFormData &&
          appliedDataMask?.filterState?.value === undefined &&
          !wasAwaitingAutoSelect &&
          !cascadeClearedIdsRef.current.has(filter.id);

        const isAutoSelectEvaluatedOnLoad =
          autoSelectEnabled &&
          !!dataMask.filterState?.autoSelectEvaluated &&
          !appliedDataMask?.filterState?.autoSelectEvaluated &&
          appliedDataMask?.filterState?.value === undefined &&
          !wasAwaitingAutoSelect &&
          !cascadeClearedIdsRef.current.has(filter.id);

        // Auto-apply when filter has value but empty extraFormData in applied state
        // This fixes the bug where defaultDataMask.filterState.value exists but extraFormData is empty
        // Only auto-apply if: value matches what's applied AND extraFormData is missing in applied but present in incoming
        const needsAutoApply =
          resolvesAppliedReseed ||
          isAutoSelectedOnLoad ||
          isAutoSelectEvaluatedOnLoad ||
          (!(
            autoSelectEnabled &&
            dataMask.filterState?.autoSelectEvaluated &&
            incomingValue === null
          ) &&
            appliedDataMask?.filterState?.value !== undefined &&
            dataMask.filterState?.value !== undefined &&
            isEqual(
              appliedDataMask.filterState.value,
              dataMask.filterState.value,
            ) &&
            (!appliedDataMask?.extraFormData ||
              Object.keys(appliedDataMask.extraFormData || {}).length === 0) &&
            dataMask.extraFormData &&
            Object.keys(dataMask.extraFormData).length > 0);

        // A requiredFirst filter whose applied value was reset after
        // initialization (e.g. by the dashboard being re-hydrated) blocks the
        // dashboard until it is applied again, so it is re-applied right away.
        const isRequiredFirstUnapplied =
          appliedDataMask?.filterState?.value === undefined;

        // Force instant updating for requiredFirst filters or auto-apply when needed
        const shouldDispatch =
          !restoredFilterIds.current.has(filter.id) &&
          dataMask.filterState?.value !== undefined &&
          (((isFirstTimeInitialization || isRequiredFirstUnapplied) &&
            isRequiredFirst(filter)) ||
            needsAutoApply);

        if (shouldDispatch) {
          // Strip validateStatus before dispatching to Redux
          // validateStatus is UI-only state and shouldn't persist in Redux
          const { filterState, ...restDataMask } = stripLimitFlags(dataMask);
          const dataMaskForRedux = filterState
            ? {
                ...restDataMask,
                filterState: {
                  ...filterState,
                  validateStatus: undefined,
                },
              }
            : dataMask;
          // Completing an automatic evaluation, including a pending child
          // applied before its tab opens, is not a viewer applying an empty
          // required filter. Publish the settled state without its 1 = 0
          // predicate; keep that predicate staged until Apply is clicked.
          if (
            (isAutoSelectEvaluatedOnLoad || resolvesAppliedAutoSelect) &&
            incomingValue === null
          ) {
            dataMaskForRedux.extraFormData =
              appliedDataMask?.extraFormData ?? {};
          }
          pendingSelectionActions.current.push(
            updateDataMask(filter.id, dataMaskForRedux),
          );
        }

        // Mark filter as initialized after getting its first value WITH extraFormData
        // This ensures we don't mark it as initialized on the first sync (value but no extraFormData)
        // but do mark it after the second sync (value AND extraFormData)
        if (
          dataMask.filterState?.value !== undefined &&
          dataMask.extraFormData &&
          Object.keys(dataMask.extraFormData).length > 0 &&
          !initializedFilters.has(filter.id)
        ) {
          setInitializedFilters(prev => new Set(prev).add(filter.id));
        }

        const baseDataMask = {
          ...(getInitialDataMask(filter.id) as DataMaskWithId),
          ...dataMask,
        };

        // Recalculate validation status
        const isRequired = !!filter.controlValues?.enableEmptyFilter;
        const value = baseDataMask.filterState?.value;

        const isEmptyValue =
          value == null ||
          (Array.isArray(value) && value.length === 0) ||
          (typeof value === 'string' && value.trim() === '');

        const hasRequiredValue = isRequired && isEmptyValue;

        // Cascade clearing: when a parent filter's value changes, every
        // transitive descendant (child) dependent filter must have its
        // selection reset. Otherwise the child keeps a stale value that no
        // longer belongs to the parent's option set (e.g. Country=UK with a
        // City value only valid under USA), producing impossible filter
        // combinations that blank charts.
        const prevMask = draft[filter.id];
        const prevValue = prevMask?.filterState?.value;
        const prevExtra = prevMask?.extraFormData;
        const nextExtra = baseDataMask.extraFormData;
        // A filter resolving its own default is initialization, not a
        // dependency change, and must not clear descendants: either a
        // defaultToFirstItem filter auto-selecting on load, or a descendant
        // resolving its default after this same parent change cleared it.
        // Persisted values reach the applied state through the sync effect
        // rather than this callback, so any other first emission is a genuine
        // user selection.
        // Deliberately narrow: a cascade stages exactly this state (no previous
        // value) for every child that has a default, so widening it to those
        // would also classify a value the user picks on one while its options
        // reload as initialization -- and that child's own descendants would
        // keep selections the pick may exclude. A filter resolving its
        // configured default emits clauses its descendants then re-scope
        // against, which is the cost of telling the two apart from here.
        // An automatic pick on load is likewise initialization; a pick after
        // a parent change must re-scope its own descendants.
        const isAutoSeedInit =
          prevValue === undefined &&
          (!!filter.controlValues?.defaultToFirstItem ||
            (!!baseDataMask.filterState?.autoSelected &&
              !wasAwaitingAutoSelect));

        if (
          autoSelectEnabled &&
          prevValue === undefined &&
          baseDataMask.filterState?.autoSelected
        ) {
          pendingSelectionActions.current.push(
            logEvent(LOG_ACTIONS_NATIVE_FILTER_AUTO_SELECTED, {
              filter_id: filter.id,
              trigger: wasAwaitingAutoSelect ? 'parent_change' : 'load',
            }),
          );
        } else if (
          autoSelectEnabled &&
          prevFilterState?.autoSelected &&
          Array.isArray(prevValue) &&
          prevValue.length > 0 &&
          !baseDataMask.filterState?.autoSelected &&
          (incomingValue === null ||
            (Array.isArray(incomingValue) && incomingValue.length === 0))
        ) {
          pendingSelectionActions.current.push(
            logEvent(LOG_ACTIONS_NATIVE_FILTER_AUTO_SELECT_CLEARED, {
              filter_id: filter.id,
            }),
          );
        }
        // A filter being (re)initialized from persisted state re-emits its own
        // saved mask on mount: first the reducer's empty extraFormData, then
        // its saved clauses. Those synchronization emissions are not user
        // changes and must not cascade-clear descendants, or opening a
        // dashboard with a saved parent/child combination would wipe the child
        // with no user action. The parent only counts as "live" once it has
        // been initialized (received a value with non-empty extraFormData) or
        // when it transitions from an empty/cleared state into a real
        // selection.
        const isInitializationEmission =
          !initializedFilters.has(filter.id) &&
          prevValue !== undefined &&
          prevValue !== null;
        // The effective dependency state is the parent's extraFormData (the
        // clauses and time_range merged into descendants), not the raw
        // selected value: inverse-selection toggles change the clause while
        // the selected value stays identical.
        const parentValueChanged =
          !!prevMask &&
          !isAutoSeedInit &&
          !isInitializationEmission &&
          !isEqual(prevExtra, nextExtra);
        if (parentValueChanged) {
          const childIds = resolveTransitiveChildIds(filter.id, filters);
          childIds.forEach(childId => {
            const childMask = draft[childId];
            if (!childMask) return;
            const childFilter = filters[childId];
            if (isCascadeExempt(childFilter)) return;
            const childInScope = inScopeFilterIds.has(childId);
            childMask.extraFormData = withNativeFilterProvenance(
              { extraFormData: {} },
              childFilter?.filterType ?? '',
              childFilter?.targets?.[0],
            ).extraFormData;
            cascadeClearedIdsRef.current.add(childId);
            // A child is re-initialized rather than emptied: it holds a latch
            // until its plugin reports what its default resolves to against
            // the newly scoped options, and a child with nothing to resolve
            // settles empty when it consumes that latch.
            //
            // First-option and auto-select children stage `undefined` while
            // evaluating their newly scoped options. Other children stage the
            // cleared value, so an unopened tab or a failed reload stays empty
            // instead of applying a default against stale options.
            const { filterState } = childMask;
            if (filterState) {
              const childIsRequired =
                !!childFilter?.controlValues?.enableEmptyFilter;
              Object.assign(filterState, getCascadeStagedState(childFilter));
              // Out-of-scope descendants are staged Apply-safe: an error
              // status would disable Apply one tab away. Apply still commits
              // their cleared mask (see cascadeClearedIdsRef), so the other
              // tab's charts drop the selection the parent no longer allows.
              filterState.validateStatus =
                childInScope && childIsRequired ? 'error' : undefined;
            }
            // Every non-exempt child gets the latch, default or not. Besides
            // resolving a default it is also what tells the plugin to drop the
            // view state the parent's old value scoped: a pending search
            // debounce, a server-side search term, the text still in the box.
            // A child with no default consumes it by settling empty.
            //
            // Set whether or not the child is on screen: an out-of-scope one
            // consumes it when its tab brings it back, and until then nothing
            // is mounted to.
            setCascadeReinitTriggers(prev => ({
              ...prev,
              [childId]: (prev[childId] ?? 0) + 1,
            }));
          });
        }

        draft[filter.id] = {
          ...baseDataMask,
          filterState: {
            ...baseDataMask.filterState,
            validateStatus:
              hasRequiredValue || baseDataMask.filterState?.limitInvalid
                ? 'error'
                : undefined,
          },
        };
      });
      dataMaskSelectedRef.current = next;
      setDataMaskSelected(next);
    },
    [
      dispatch,
      setDataMaskSelected,
      initializedFilters,
      setInitializedFilters,
      dataMaskApplied,
      inScopeFilterIds,
      filters,
    ],
  );

  useEffect(() => {
    if (previousFilters && dashboardId === previousDashboardId) {
      const updates: Record<string, DataMaskWithId> = {};
      Object.values(filters).forEach(currentFilter => {
        const previousFilter = previousFilters?.[currentFilter.id];
        if (!previousFilter) {
          return;
        }
        const currentType = currentFilter.filterType;
        const currentTargets = currentFilter.targets;
        const currentDataMask = currentFilter.defaultDataMask;
        const previousType = previousFilter?.filterType;
        const previousTargets = previousFilter?.targets;
        const previousDataMask = previousFilter?.defaultDataMask;
        const typeChanged = currentType !== previousType;
        const targetsChanged = !isEqual(currentTargets, previousTargets);
        const dataMaskChanged = !isEqual(currentDataMask, previousDataMask);

        if (typeChanged || targetsChanged || dataMaskChanged) {
          updates[currentFilter.id] = getInitialDataMask(
            currentFilter.id,
          ) as DataMaskWithId;
        }
      });

      if (!isEmpty(updates)) {
        setDataMaskSelected(draft => ({ ...draft, ...updates }));
      }
    }
  }, [dashboardId, filters, previousDashboardId, setDataMaskSelected]);

  const dataMaskAppliedText = stringifyWithBigInt(dataMaskApplied);
  const prevDataMaskAppliedRef = useRef(dataMaskApplied);

  useEffect(() => {
    const dashboardChanged = dashboardId !== previousDashboardId;

    if (dashboardChanged) {
      restoredFilterIds.current.clear();
      setDataMaskSelected(() => dataMaskApplied);
    } else {
      const prevApplied = prevDataMaskAppliedRef.current;

      // Only sync filters whose applied state actually changed
      setDataMaskSelected(prev => {
        let hasChanges = false;
        const updated = { ...prev };

        Object.entries(dataMaskApplied).forEach(([filterId, appliedMask]) => {
          const prevAppliedMask = prevApplied[filterId];
          const appliedChanged = !isEqual(appliedMask, prevAppliedMask);
          const notInitialized = !prev[filterId];

          if (appliedChanged || notInitialized) {
            updated[filterId] = keepLimitFlags(prev[filterId], appliedMask);
            hasChanges = true;
          }
        });

        // Remove stale entries that no longer exist in dataMaskApplied
        Object.keys(updated).forEach(filterId => {
          if (
            !isChartCustomization(filterId) &&
            !(filterId in dataMaskApplied)
          ) {
            delete updated[filterId];
            hasChanges = true;
          }
        });

        return hasChanges ? updated : prev;
      });
    }

    prevDataMaskAppliedRef.current = dataMaskApplied;
  }, [dataMaskApplied, setDataMaskSelected, dashboardId, previousDashboardId]);

  // Dependents a Markdown link cleared in the applied state, mapped to whether
  // they have a default to resolve.
  const pendingLinkReinitRef = useRef<Map<string, boolean>>(new Map());
  useEffect(
    () =>
      subscribeCascadeReinit(filterIds => {
        filterIds.forEach(filterId => {
          pendingLinkReinitRef.current.set(
            filterId,
            hasDefaultToResolve(filters[filterId]),
          );
        });
      }),
    [filters],
  );

  // Runs after the sync above has copied the link's applied state into the
  // selection, so the latch is only set once the plugins see the parent's new
  // value and the staged dependents, not the selection being replaced. The
  // dependents are already applied, so those with a default commit what they
  // resolve to as soon as it arrives, as after an Apply.
  useEffect(() => {
    const linkReinit = pendingLinkReinitRef.current;
    if (!linkReinit.size) return;
    pendingLinkReinitRef.current = new Map();
    linkReinit.forEach((hasDefault, filterId) => {
      if (hasDefault) awaitingReseedIdsRef.current.add(filterId);
    });
    setCascadeReinitTriggers(prev => {
      const next = { ...prev };
      linkReinit.forEach((_, filterId) => {
        next[filterId] = (next[filterId] ?? 0) + 1;
      });
      return next;
    });
  }, [dataMaskApplied]);

  useEffect(() => {
    // embedded users can't persist filter combinations
    if (user?.userId) {
      publishDataMask(history, dashboardId, updateKey, dataMaskApplied, tabId);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [dashboardId, dataMaskAppliedText, history, updateKey, tabId]);

  const pendingChartCustomizations = useSelector<
    RootState,
    Record<string, ChartCustomization> | undefined
  >(state => state.dashboardInfo.pendingChartCustomizations);

  const handlePendingCustomizationDataMaskChange = useCallback(
    (customizationId: string, dataMask: DataMask) => {
      setPendingCustomizationDataMasks(prev => ({
        ...prev,
        [customizationId]: dataMask,
      }));
    },
    [],
  );

  const handleApply = useCallback(() => {
    releaseFilterKeyPublish();
    setUpdateKey(1);

    const filtersToApply = getFiltersToApply(
      visibleDataMaskSelected,
      inScopeFilterIds,
      cascadeClearedIdsRef.current,
    );

    dispatch(
      logEvent(LOG_ACTIONS_CHANGE_DASHBOARD_FILTER, {
        filters: getAppliedFilterLogPayload(
          filtersToApply,
          filters,
          dataMaskSelected,
        ),
      }),
    );
    if (limitsMode === 'on') {
      dispatch(
        setTimeRangeUserApply(
          Object.fromEntries(
            filtersToApply
              .filter(
                filterId =>
                  (filters[filterId] as Filter | undefined)?.filterType ===
                  'filter_time',
              )
              .map(filterId => [
                filterId,
                dataMaskSelected[filterId]?.filterState?.value || NO_TIME_RANGE,
              ]),
          ),
        ),
      );
    }

    filtersToApply.forEach(filterId => {
      const dataMask = dataMaskSelected[filterId];
      if (dataMask) {
        if (
          cascadeClearedIdsRef.current.has(filterId) &&
          isEmptyFilterValue(
            dataMask.filterState?.value,
            filters[filterId] && 'filterType' in filters[filterId]
              ? filters[filterId].filterType
              : undefined,
          ) &&
          hasDefaultToResolve(filters[filterId])
        ) {
          awaitingReseedIdsRef.current.add(filterId);
        }
        dispatch(updateDataMask(filterId, stripLimitFlags(dataMask)));
      }
    });
    restoredFilterIds.current.clear();
    cascadeClearedIdsRef.current = new Set();

    if (
      pendingCustomizationDataMasks &&
      Object.keys(pendingCustomizationDataMasks).length > 0
    ) {
      Object.entries(pendingCustomizationDataMasks).forEach(
        ([customizationId, dataMask]) => {
          const customizationFilterId = customizationId;
          if (dataMask) {
            dispatch(updateDataMask(customizationFilterId, dataMask));
          }
        },
      );
    }

    if (
      pendingChartCustomizations &&
      Object.keys(pendingChartCustomizations).length > 0
    ) {
      // Skip pending items no longer in the config; re-saving a deleted one
      // makes the backend append it back, resurrecting the control.
      const existingCustomizationIds = new Set(
        visibleChartCustomizationValues.map(item => item.id),
      );
      const pendingItems = (
        Object.values(pendingChartCustomizations).filter(Boolean) as (
          | ChartCustomization
          | ChartCustomizationDivider
        )[]
      ).filter(item => existingCustomizationIds.has(item.id));

      if (canEdit && !isManagedExternally && pendingItems.length > 0) {
        // The thunk reports save failures; Apply must consume its rejection.
        dispatch(saveChartCustomization(pendingItems, [])).catch(() => {});
      }
      dispatch(clearAllPendingChartCustomizations());
      setPendingCustomizationDataMasks({});
    } else if (hasClearedChartCustomizations) {
      const clearedChartCustomizations = chartCustomizationValues.map(item =>
        isHiddenSemanticCustomization(item)
          ? item
          : {
              ...item,
              targets: [clearedCustomizationTarget(item.targets?.[0])] as [
                Partial<NativeFilterTarget>,
              ],
            },
      );

      visibleChartCustomizationValues.forEach(item => {
        dispatch(removeDataMask(item.id));
      });

      dispatch(clearAllChartCustomizationsFromMetadata());

      if (canEdit && !isManagedExternally) {
        // The thunk reports save failures; Clear must consume its rejection.
        dispatch(saveChartCustomization(clearedChartCustomizations, [])).catch(
          () => {},
        );
      }
    }

    setHasClearedChartCustomizations(false);
  }, [
    dataMaskSelected,
    visibleDataMaskSelected,
    dispatch,
    filters,
    limitsMode,
    inScopeFilterIds,
    pendingChartCustomizations,
    pendingCustomizationDataMasks,
    hasClearedChartCustomizations,
    chartCustomizationValues,
    visibleChartCustomizationValues,
    canEdit,
    isManagedExternally,
  ]);

  const handleRestoreDefaults = useCallback(() => {
    const defaults: Record<string, DataMask> = {};
    const triggers: Record<string, DataMask> = {};
    nativeFilterValues.forEach(
      ({ id, defaultDataMask, filterType, targets }) => {
        if (
          !inScopeFilterIds.has(id) ||
          viewerLockedFilterIds.has(id) ||
          !defaultDataMask
        )
          return;
        const mask = withNativeFilterProvenance(
          {
            filterState: defaultDataMask.filterState ?? {},
            extraFormData: defaultDataMask.extraFormData ?? {},
          },
          filterType,
          targets?.[0],
        );
        defaults[id] = mask;
        if (filterType === 'filter_select') triggers[id] = mask;
        restoredFilterIds.current.add(id);
        awaitingReseedIdsRef.current.delete(id);
      },
    );
    setInitializedFilters(prev => new Set([...prev, ...Object.keys(defaults)]));
    setDataMaskSelected(draft => {
      Object.entries(defaults).forEach(([id, mask]) => {
        draft[id] = { ...draft[id], id, ...mask };
      });
    });
    setCascadeReinitTriggers(prev =>
      Object.fromEntries(
        Object.entries(prev).filter(([id]) => !(id in defaults)),
      ),
    );
    setClearAllTriggers(prev => ({ ...prev, ...triggers }));
  }, [
    inScopeFilterIds,
    nativeFilterValues,
    setDataMaskSelected,
    viewerLockedFilterIds,
  ]);

  const handleClearAll = useCallback(() => {
    const newClearAllTriggers = { ...clearAllTriggers };

    nativeFilterValues.forEach(filter => {
      const { id, filterType } = filter;

      // Only clear in-scope filters
      if (!inScopeFilterIds.has(id) || viewerLockedFilterIds.has(id)) return;
      // The time range limits need a Time Range filter value
      if (timeFiltersKeptOnClear.includes(id)) return;

      // Cleared values stage as explicit null ([null, null] for ranges), never
      // undefined: the select plugin's init effect treats undefined as
      // "uninitialized" and would re-apply default values once the clear-all
      // trigger completes.
      const clearedValue = getClearedValue(filterType);
      const isRequired = !!filter.controlValues?.enableEmptyFilter;
      if (dataMaskSelected[id]) {
        // Stage the cleared value locally; do NOT dispatch to Redux here.
        // Persistence happens when the user clicks Apply.
        // A plugin first mounted by this clear (e.g. a stale semantic filter
        // whose warning is dismissed) must not auto-apply as requiredFirst.
        setInitializedFilters(prev => new Set(prev).add(id));
        setDataMaskSelected(draft => {
          draft[id].extraFormData = withNativeFilterProvenance(
            { extraFormData: {} },
            filterType,
            filter.targets?.[0],
          ).extraFormData;
          const { filterState } = draft[id];
          if (filterState) {
            filterState.value = clearedValue;
            filterState.validateStatus = isRequired ? 'error' : undefined;
          }
        });
        newClearAllTriggers[id] = true;
      }
    });

    const allDataMasks = { ...dataMaskSelected, ...dataMaskApplied };
    const hasCustomizationDataMasks = visibleChartCustomizationValues.some(
      item => item.id in allDataMasks,
    );
    const hasSavedCustomizations = visibleChartCustomizationValues.some(
      item => {
        if (item.removed) return false;
        const mask = dataMaskApplied[item.id] || dataMaskSelected[item.id];
        return extractLabel(mask?.filterState) !== null;
      },
    );

    if (hasCustomizationDataMasks || hasSavedCustomizations) {
      visibleChartCustomizationValues.forEach(item => {
        setDataMaskSelected(draft => {
          draft[item.id] = {
            id: item.id,
            filterState: { value: null },
            ownState: { column: null },
            extraFormData: {},
          };
        });
      });

      dispatch(clearAllPendingChartCustomizations());
      setPendingCustomizationDataMasks({});
      setHasClearedChartCustomizations(true);
    }

    setClearAllTriggers(newClearAllTriggers);
  }, [
    dataMaskSelected,
    dataMaskApplied,
    nativeFilterValues,
    inScopeFilterIds,
    setDataMaskSelected,
    chartCustomizationValues,
    visibleChartCustomizationValues,
    clearAllTriggers,
    dispatch,
    timeFiltersKeptOnClear,
    viewerLockedFilterIds,
  ]);

  const handleClearAllComplete = useCallback((filterId: string) => {
    setClearAllTriggers(prev => {
      const newTriggers = { ...prev };
      delete newTriggers[filterId];
      return newTriggers;
    });
  }, []);

  const handleCascadeReinitComplete = useCallback((filterId: string) => {
    setCascadeReinitTriggers(prev => {
      const newTriggers = { ...prev };
      delete newTriggers[filterId];
      return newTriggers;
    });
  }, []);

  useFilterUpdates(dataMaskSelected, setDataMaskSelected);

  const hasPendingChartCustomizations =
    pendingChartCustomizations &&
    Object.keys(pendingChartCustomizations).length > 0;

  const hasMissingRequiredChartCustomization =
    visibleChartCustomizationValues.some(item => {
      if (item.removed) return false;

      const required = !!item.controlValues?.enableEmptyFilter;
      if (!required) return false;

      const mask =
        pendingCustomizationDataMasks?.[item.id] || dataMaskSelected[item.id];
      const hasValue = extractLabel(mask?.filterState) !== null;

      return !hasValue;
    }) || false;

  // Memoized because the names reach ActionButtons through a memo of its own:
  // a fresh array identity every render would rebuild the action buttons on
  // every render of the bar.
  const { isDisabled: checkResult, missingRequiredFilterNames } =
    useMemo(() => {
      const applyState = getApplyState(
        visibleDataMaskSelected,
        visibleDataMaskApplied,
        filtersInScope
          .filter(isNativeFilter)
          .filter(({ id }) => !viewerLockedFilterIds.has(id)),
        nativeFilterValues,
      );
      return {
        isDisabled: applyState.isDisabled,
        // Named so the Apply button can say which filters are holding it back; a
        // dependent filter emptied under "More filters" is otherwise invisible.
        missingRequiredFilterNames: applyState.missingRequiredFilters.map(
          filter => getFilterDisplayName(filter) || filter.name,
        ),
      };
    }, [
      filtersInScope,
      nativeFilterValues,
      viewerLockedFilterIds,
      visibleDataMaskApplied,
      visibleDataMaskSelected,
    ]);

  const limitsBlockApply =
    limitsMode === 'loading' ||
    (limitsMode !== 'off' && invalidDrafts.anyInvalid) ||
    limitsMode === 'failed' ||
    Object.values(dataMaskSelected).some(
      dataMask => dataMask?.filterState?.limitInvalid,
    ) ||
    Object.entries(serverMarks).some(
      ([filterId, mark]) =>
        dataMaskSelected[filterId]?.filterState?.value === mark.value,
    );

  // Apply filters points at the reason the limits block it, only at an
  // element in the page: the first invalid filter's error, else the alert.
  const [applyDescribedBy, setApplyDescribedBy] = useState<string>();
  useEffect(() => {
    if (limitsMode === 'off') {
      return;
    }
    const ids =
      limitsBlockApply && limitsMode !== 'loading'
        ? [
            ...nativeFilterValues
              .filter(
                ({ id }) =>
                  dataMaskSelected[id]?.filterState?.limitInvalid ||
                  (serverMarks[id] &&
                    dataMaskSelected[id]?.filterState?.value ===
                      serverMarks[id].value),
              )
              .map(({ id }) => `${id}-limit-error`),
            LIMITS_FAILED_TEXT_ID,
            LIMITS_ALERT_TEXT_ID,
          ]
        : [];
    setApplyDescribedBy(ids.find(id => document.getElementById(id)));
  }, [
    limitsBlockApply,
    limitsMode,
    nativeFilterValues,
    dataMaskSelected,
    serverMarks,
  ]);

  const isApplyDisabled =
    limitsBlockApply ||
    (checkResult &&
      !hasPendingChartCustomizations &&
      !hasClearedChartCustomizations) ||
    hasMissingRequiredChartCustomization;

  const isInitialized = useInitialization();

  // A viewer of a dashboard whose filters are all hidden has nothing to
  // apply, clear or reset.
  const { isViewerView, hiddenTotalCount } = useHiddenFiltersSummary();
  const hasNoViewerControls =
    isViewerView &&
    hiddenTotalCount > 0 &&
    viewerLockedFilterIds.size ===
      filterValues.filter(({ type }) => type === 'NATIVE_FILTER').length &&
    visibleChartCustomizationValues.length === 0 &&
    !filterValues.some(isFilterDivider);

  const actions = useMemo(
    () =>
      hasNoViewerControls ? null : (
        <ActionButtons
          filterBarOrientation={orientation}
          onApply={handleApply}
          onClearAll={handleClearAll}
          dataMaskSelected={dataMaskSelected}
          dataMaskApplied={dataMaskApplied}
          isApplyDisabled={isApplyDisabled}
          chartCustomizationItems={visibleChartCustomizationValues}
          hasOutOfScopeRequiredFilters={hasOutOfScopeRequiredFilters}
          lockedFilterIds={viewerLockedFilterIds}
          applyDescribedBy={applyDescribedBy}
          missingRequiredFilterNames={missingRequiredFilterNames}
        />
      ),
    [
      hasNoViewerControls,
      viewerLockedFilterIds,
      applyDescribedBy,
      orientation,
      handleApply,
      handleClearAll,
      dataMaskSelected,
      dataMaskApplied,
      isApplyDisabled,
      visibleChartCustomizationValues,
      hasOutOfScopeRequiredFilters,
      missingRequiredFilterNames,
    ],
  );

  const filterBarComponent =
    orientation === FilterBarOrientation.Horizontal ? (
      <Horizontal
        actions={actions}
        canEdit={canEdit}
        dashboardId={dashboardId}
        dataMaskSelected={dataMaskSelected}
        filterValues={filterValues}
        chartCustomizationValues={visibleChartCustomizationValues}
        isInitialized={isInitialized}
        onRestoreDefaults={
          hasNoViewerControls ? undefined : handleRestoreDefaults
        }
        onSelectionChange={handleFilterSelectionChange}
        onPendingCustomizationDataMaskChange={
          handlePendingCustomizationDataMaskChange
        }
        clearAllTriggers={clearAllTriggers}
        onClearAllComplete={handleClearAllComplete}
        cascadeReinitTriggers={cascadeReinitTriggers}
        onCascadeReinitComplete={handleCascadeReinitComplete}
      />
    ) : verticalConfig ? (
      <Vertical
        actions={actions}
        canEdit={canEdit}
        dataMaskSelected={dataMaskSelected}
        filtersOpen={verticalConfig.filtersOpen}
        filterValues={filterValues}
        chartCustomizationValues={visibleChartCustomizationValues}
        isInitialized={isInitialized}
        height={verticalConfig.height}
        offset={verticalConfig.offset}
        onRestoreDefaults={
          hasNoViewerControls ? undefined : handleRestoreDefaults
        }
        onSelectionChange={handleFilterSelectionChange}
        onPendingCustomizationDataMaskChange={
          handlePendingCustomizationDataMaskChange
        }
        toggleFiltersBar={verticalConfig.toggleFiltersBar}
        width={verticalConfig.width}
        mobileMode={verticalConfig.mobileMode}
        clearAllTriggers={clearAllTriggers}
        onClearAllComplete={handleClearAllComplete}
        cascadeReinitTriggers={cascadeReinitTriggers}
        onCascadeReinitComplete={handleCascadeReinitComplete}
      />
    ) : null;

  return (
    <TimeRangeDraftContext.Provider value={invalidDrafts.setDraftInvalid}>
      {hidden ? (
        <HiddenFilterBar>{filterBarComponent}</HiddenFilterBar>
      ) : (
        filterBarComponent
      )}
    </TimeRangeDraftContext.Provider>
  );
};
export default memo(FilterBar);
