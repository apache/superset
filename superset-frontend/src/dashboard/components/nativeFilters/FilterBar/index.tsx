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
  usePrevious,
  NativeFilterTarget,
  ChartCustomization,
  ChartCustomizationDivider,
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
import { isChartCustomization } from '../FiltersConfigModal/utils';
import {
  checkIsApplyDisabled,
  clearedCustomizationTarget,
  getAppliedFilterLogPayload,
  getFiltersToApply,
  isRequiredFirst,
} from './utils';
import { extractLabel } from '../selectors';
import {
  isHiddenSemanticCustomization,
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
  useSelectFiltersInScope,
  useChartCustomizationConfiguration,
} from '../state';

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

// Canonical cleared value for a filter of a given type. Range filters stage
// [null, null] (bare null is ignored by RangeFilterPlugin's sync effect),
// everything else stages null so the select plugin treats it as a cleared
// value rather than an uninitialized one that re-applies defaults. A
// defaultToFirstItem stage is one exception: it resolves to the first option
// of its new scope and must stage undefined for the select's init effect to
// re-seed it.
const getClearedValue = (filterType?: string, defaultToFirstItem?: boolean) =>
  defaultToFirstItem
    ? undefined
    : filterType === 'filter_range'
      ? [null, null]
      : null;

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
    const dataMask = JSON.stringify(dataMaskSelected);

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
      // Manually reconstruct the search string to preserve Rison filter encoding
      let searchString = newParams.toString();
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
  const inScopeFilterIds = useMemo(
    () => new Set(filtersInScope.map(f => f.id)),
    [filtersInScope],
  );

  const hasOutOfScopeRequiredFilters = useMemo(
    () =>
      nativeFilterValues.some(
        filter =>
          !inScopeFilterIds.has(filter.id) &&
          !!filter.controlValues?.enableEmptyFilter,
      ),
    [nativeFilterValues, inScopeFilterIds],
  );

  const [clearAllTriggers, setClearAllTriggers] = useState<
    Record<string, boolean>
  >({});
  const [cascadeClearTriggers, setCascadeClearTriggers] = useState<
    Record<string, boolean>
  >({});
  const [initializedFilters, setInitializedFilters] = useState<Set<string>>(
    new Set(),
  );
  // Descendants whose selection a parent change has cleared since the last
  // Apply. Apply commits their cleared mask even when they are out of scope,
  // so a tab that is not visible never keeps a selection its parent no longer
  // allows.
  const cascadeClearedIdsRef = useRef<Set<string>>(new Set());
  // defaultToFirstItem descendants whose cleared (undefined) value was
  // applied before their re-scoped options loaded. The first option they
  // resolve to is applied as soon as it arrives, so the control never shows a
  // selection the charts are not using.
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

        // A cascade-cleared defaultToFirstItem filter whose cleared value was
        // applied before its new options loaded commits the first option it
        // resolves to, instead of waiting for a second Apply.
        const isAwaitingReseed = awaitingReseedIdsRef.current.has(filter.id);
        // Likewise an auto-select filter whose pending state was applied
        // (Apply clicked before it settled, or restored from the URL) commits
        // the value it settles on, including a cleared one.
        const resolvesAppliedAutoSelect =
          autoSelectEnabled &&
          !!appliedDataMask?.filterState?.autoSelectPending &&
          appliedDataMask.filterState.value === undefined &&
          incomingValue !== undefined;
        const resolvesAppliedReseed =
          resolvesAppliedAutoSelect ||
          (isAwaitingReseed &&
            appliedDataMask?.filterState?.value === undefined &&
            incomingValue !== undefined &&
            hasIncomingExtraFormData);
        if (
          resolvesAppliedReseed ||
          (isAwaitingReseed &&
            appliedDataMask?.filterState?.value !== undefined)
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

        // Force instant updating for requiredFirst filters or auto-apply when needed
        const shouldDispatch =
          dataMask.filterState?.value !== undefined &&
          ((isFirstTimeInitialization && isRequiredFirst(filter)) ||
            needsAutoApply);

        if (shouldDispatch) {
          // Strip validateStatus before dispatching to Redux
          // validateStatus is UI-only state and shouldn't persist in Redux
          const { filterState, ...restDataMask } = dataMask;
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
        // Filters configured with defaultToFirstItem auto-select their first
        // option on load. That seed is initialization, not a dependency
        // change, and must not clear descendants. Persisted values reach the
        // applied state through the sync effect rather than this callback, so
        // any other first emission is a genuine user selection.
        // An auto-select pick on load is the same kind of seed. One that
        // resolves a parent change is a real change of this filter's value,
        // so its own dependents re-evaluate against it.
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
            const childInScope = inScopeFilterIds.has(childId);
            childMask.extraFormData = withNativeFilterProvenance(
              { extraFormData: {} },
              childFilter?.filterType ?? '',
              childFilter?.targets?.[0],
            ).extraFormData;
            cascadeClearedIdsRef.current.add(childId);
            const { filterState } = childMask;
            if (filterState) {
              const childIsRequired =
                !!childFilter?.controlValues?.enableEmptyFilter;
              // An auto-select child stages undefined and stays
              // pending until its plugin has evaluated the re-scoped options;
              // dependent filters wait for it before fetching their own.
              const childAwaitsAutoSelect = isAutoSelectSingleValueEnabled(
                childFilter?.filterType,
                childFilter?.controlValues,
              );
              // A defaultToFirstItem child stages undefined (not null) so the
              // Select plugin's init effect re-seeds the first option of the
              // newly-scoped set: clearing it to null would leave it empty even
              // though its whole purpose is to resolve to the first value.
              filterState.value = getClearedValue(
                childFilter?.filterType,
                childFilter?.controlValues?.defaultToFirstItem ||
                  childAwaitsAutoSelect,
              );
              // The plugin of a pending child still reads the marker to tell
              // the viewer an automatic pick was cleared.
              if (!childAwaitsAutoSelect) {
                filterState.autoSelected = undefined;
              }
              filterState.autoSelectPending =
                childAwaitsAutoSelect || undefined;
              // Out-of-scope descendants are staged Apply-safe: an error
              // status would disable Apply one tab away. Apply still commits
              // their cleared mask (see cascadeClearedIdsRef), so the other
              // tab's charts drop the selection the parent no longer allows.
              filterState.validateStatus =
                childInScope && childIsRequired ? 'error' : undefined;
            }
            // Only in-scope Select children consume a visual clear trigger.
            // Range/Time descendants sync their cleared state from the staged
            // value, and an unconsumed trigger would fire later if the filter
            // were edited into a Select.
            if (childInScope && childFilter?.filterType === 'filter_select') {
              setCascadeClearTriggers(prev => ({
                ...prev,
                [childId]: true,
              }));
            }
          });
        }

        draft[filter.id] = {
          ...baseDataMask,
          filterState: {
            ...baseDataMask.filterState,
            validateStatus: hasRequiredValue ? 'error' : undefined,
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

  const dataMaskAppliedText = JSON.stringify(dataMaskApplied);
  const prevDataMaskAppliedRef = useRef(dataMaskApplied);

  useEffect(() => {
    const dashboardChanged = dashboardId !== previousDashboardId;

    if (dashboardChanged) {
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
            updated[filterId] = appliedMask;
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

    filtersToApply.forEach(filterId => {
      const dataMask = dataMaskSelected[filterId];
      if (dataMask) {
        if (
          cascadeClearedIdsRef.current.has(filterId) &&
          dataMask.filterState?.value === undefined &&
          filters[filterId]?.controlValues?.defaultToFirstItem
        ) {
          awaitingReseedIdsRef.current.add(filterId);
        }
        dispatch(updateDataMask(filterId, dataMask));
      }
    });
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
    inScopeFilterIds,
    pendingChartCustomizations,
    pendingCustomizationDataMasks,
    hasClearedChartCustomizations,
    chartCustomizationValues,
    visibleChartCustomizationValues,
    canEdit,
    isManagedExternally,
  ]);

  const handleClearAll = useCallback(() => {
    const newClearAllTriggers = { ...clearAllTriggers };

    nativeFilterValues.forEach(filter => {
      const { id, filterType } = filter;

      // Only clear in-scope filters
      if (!inScopeFilterIds.has(id)) return;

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
  ]);

  const handleClearAllComplete = useCallback((filterId: string) => {
    setClearAllTriggers(prev => {
      const newTriggers = { ...prev };
      delete newTriggers[filterId];
      return newTriggers;
    });
  }, []);

  const handleCascadeClearComplete = useCallback((filterId: string) => {
    setCascadeClearTriggers(prev => {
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

  const checkResult = checkIsApplyDisabled(
    visibleDataMaskSelected,
    visibleDataMaskApplied,
    filtersInScope.filter(isNativeFilter),
    nativeFilterValues,
  );

  const isApplyDisabled =
    (checkResult &&
      !hasPendingChartCustomizations &&
      !hasClearedChartCustomizations) ||
    hasMissingRequiredChartCustomization;

  const isInitialized = useInitialization();

  const actions = useMemo(
    () => (
      <ActionButtons
        filterBarOrientation={orientation}
        onApply={handleApply}
        onClearAll={handleClearAll}
        dataMaskSelected={dataMaskSelected}
        dataMaskApplied={dataMaskApplied}
        isApplyDisabled={isApplyDisabled}
        chartCustomizationItems={visibleChartCustomizationValues}
        hasOutOfScopeRequiredFilters={hasOutOfScopeRequiredFilters}
      />
    ),
    [
      orientation,
      handleApply,
      handleClearAll,
      dataMaskSelected,
      dataMaskApplied,
      isApplyDisabled,
      visibleChartCustomizationValues,
      hasOutOfScopeRequiredFilters,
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
        onSelectionChange={handleFilterSelectionChange}
        onPendingCustomizationDataMaskChange={
          handlePendingCustomizationDataMaskChange
        }
        clearAllTriggers={clearAllTriggers}
        onClearAllComplete={handleClearAllComplete}
        cascadeClearTriggers={cascadeClearTriggers}
        onCascadeClearComplete={handleCascadeClearComplete}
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
        onSelectionChange={handleFilterSelectionChange}
        onPendingCustomizationDataMaskChange={
          handlePendingCustomizationDataMaskChange
        }
        toggleFiltersBar={verticalConfig.toggleFiltersBar}
        width={verticalConfig.width}
        mobileMode={verticalConfig.mobileMode}
        clearAllTriggers={clearAllTriggers}
        onClearAllComplete={handleClearAllComplete}
        cascadeClearTriggers={cascadeClearTriggers}
        onCascadeClearComplete={handleCascadeClearComplete}
      />
    ) : null;

  return hidden ? (
    <HiddenFilterBar>{filterBarComponent}</HiddenFilterBar>
  ) : (
    filterBarComponent
  );
};
export default memo(FilterBar);
