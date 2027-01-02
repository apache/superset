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
  Filter,
  FilterConfiguration,
  Filters,
  SupersetApiError,
  parseErrorJson,
  makeApi,
  Divider,
  ChartCustomization,
  ChartCustomizationDivider,
} from '@superset-ui/core';
import { t } from '@apache-superset/core/translation';
import { Dispatch } from 'redux';
import { RootState } from 'src/dashboard/types';
import { cloneDeep, omit } from 'lodash-es';
import { addDangerToast } from 'src/components/MessageToasts/actions';
import { setDataMaskForFilterChangesComplete } from 'src/dataMask/actions';
import { logEvent } from 'src/logger/actions';
import {
  LOG_ACTIONS_NATIVE_FILTER_AUTO_SELECT_DISABLED,
  LOG_ACTIONS_NATIVE_FILTER_AUTO_SELECT_ENABLED,
} from 'src/logger/LogUtils';
import { triggerQuery } from 'src/components/Chart/chartAction';
import { HYDRATE_DASHBOARD } from './hydrate';
import { setChartFilterOverride } from './dashboardState';
import {
  dashboardInfoChanged,
  nativeFiltersConfigChanged,
} from './dashboardInfo';
import { SaveFilterChangesType } from '../components/nativeFilters/FiltersConfigModal/types';

export const SET_NATIVE_FILTERS_CONFIG_BEGIN =
  'SET_NATIVE_FILTERS_CONFIG_BEGIN';
export interface SetNativeFiltersConfigBegin {
  type: typeof SET_NATIVE_FILTERS_CONFIG_BEGIN;
  filterConfig: FilterConfiguration;
}

export const SET_NATIVE_FILTERS_CONFIG_COMPLETE =
  'SET_NATIVE_FILTERS_CONFIG_COMPLETE';
export interface SetNativeFiltersConfigComplete {
  type: typeof SET_NATIVE_FILTERS_CONFIG_COMPLETE;
  filterChanges: Array<
    Filter | Divider | ChartCustomization | ChartCustomizationDivider
  >;
  deletedIds?: string[];
}

export const SET_NATIVE_FILTERS_CONFIG_FAIL = 'SET_NATIVE_FILTERS_CONFIG_FAIL';
export interface SetNativeFiltersConfigFail {
  type: typeof SET_NATIVE_FILTERS_CONFIG_FAIL;
  filterConfig: FilterConfiguration;
}
export const SET_IN_SCOPE_STATUS_OF_FILTERS = 'SET_IN_SCOPE_STATUS_OF_FILTERS';
export interface SetInScopeStatusOfFilters {
  type: typeof SET_IN_SCOPE_STATUS_OF_FILTERS;
  filterConfig: FilterConfiguration;
}

const isFilterChangesEmpty = (filterChanges: SaveFilterChangesType) =>
  Object.values(filterChanges).every(
    array => Array.isArray(array) && !array.length,
  );

const isAutoSelectOn = (filter?: Filters[string]) =>
  !!filter &&
  'controlValues' in filter &&
  !!filter.controlValues?.autoSelectSingleValue;

/** Records every saved filter whose "Auto-select" setting was switched. */
const logAutoSelectSettingChanges = (
  dispatch: Dispatch,
  modified: (Filter | Divider)[],
  oldFilters: Filters | undefined,
) => {
  modified.forEach(filter => {
    const wasOn = isAutoSelectOn(oldFilters?.[filter.id]);
    const isOn = isAutoSelectOn(filter);
    if (wasOn !== isOn) {
      logEvent(
        isOn
          ? LOG_ACTIONS_NATIVE_FILTER_AUTO_SELECT_ENABLED
          : LOG_ACTIONS_NATIVE_FILTER_AUTO_SELECT_DISABLED,
        { filter_id: filter.id },
      )(dispatch);
    }
  });
};

/**
 * A chart's own value was picked for the filter as it was before: drop it when
 * that filter is edited or deleted, and query the chart again.
 */
const resetChartFilterOverrides = (
  dispatch: Dispatch,
  getState: () => RootState,
  filterIds: string[],
) => {
  Object.entries(getState().dashboardState?.chartFilterOverrides ?? {}).forEach(
    ([chartId, overrides]) => {
      const stale = filterIds.filter(id => overrides[id]);
      if (!stale.length) return;
      stale.forEach(filterId => {
        dispatch(setChartFilterOverride(Number(chartId), filterId));
      });
      dispatch(triggerQuery(true, Number(chartId)));
    },
  );
};

export const setFilterConfiguration =
  (filterChanges: SaveFilterChangesType) =>
  async (dispatch: Dispatch, getState: () => RootState) => {
    if (isFilterChangesEmpty(filterChanges)) {
      return;
    }

    const { id } = getState().dashboardInfo;
    const oldFilters = getState().nativeFilters?.filters;

    dispatch({
      type: SET_NATIVE_FILTERS_CONFIG_BEGIN,
      filterChanges,
    });

    const updateFilters = makeApi<SaveFilterChangesType, { result: Filter[] }>({
      method: 'PUT',
      endpoint: `/api/v1/dashboard/${id}/filters`,
    });
    try {
      const response = await updateFilters(filterChanges);
      // chartsInScope/tabsInScope are derived from the live layout, and the
      // response carries the persisted copy for every filter - including the
      // ones this save never touched, whose copy is whatever was stored when
      // the dashboard was last saved. Dropping them lets the reducers keep the
      // scopes calculateScopes already computed for this session.
      const savedFilters = response.result.map(
        filter => omit(filter, ['chartsInScope', 'tabsInScope']) as Filter,
      );
      dispatch({
        type: SET_NATIVE_FILTERS_CONFIG_COMPLETE,
        filterChanges: savedFilters,
        deletedIds: filterChanges.deleted,
      });
      dispatch(nativeFiltersConfigChanged(savedFilters));
      dispatch(setDataMaskForFilterChangesComplete(filterChanges, oldFilters));
      logAutoSelectSettingChanges(dispatch, filterChanges.modified, oldFilters);
      resetChartFilterOverrides(dispatch, getState, [
        ...filterChanges.modified.map(filter => filter.id),
        ...filterChanges.deleted,
      ]);
    } catch (err) {
      dispatch({
        type: SET_NATIVE_FILTERS_CONFIG_FAIL,
        filterConfig: filterChanges,
      });
      // No reducer acts on the FAIL action, so without a toast and a rethrow
      // the caller closes the modal as though the filters had been saved.
      const apiError = err instanceof SupersetApiError ? err : undefined;
      const status = apiError?.status;
      const original = apiError?.originalError;
      const message =
        original && typeof original === 'object' && 'message' in original
          ? typeof original.message === 'object'
            ? parseErrorJson({ message: original.message }).error
            : original.message
          : err instanceof Error
            ? err.message
            : undefined;
      const reason =
        status === 403
          ? t('you do not have permission to edit this dashboard.')
          : status === 404
            ? t('this dashboard is unavailable or you no longer have access.')
            : typeof message === 'string' && message.trim()
              ? message
              : apiError?.statusText || t('An error occurred');
      dispatch(
        addDangerToast(t('Your filter changes were not saved: %s', reason)),
      );
      throw err;
    }
  };

export const setInScopeStatusOfFilters =
  (
    filterScopes: {
      filterId: string;
      chartsInScope: number[];
      tabsInScope: string[];
    }[],
  ) =>
  async (dispatch: Dispatch, getState: () => RootState) => {
    const filters = getState().nativeFilters?.filters;
    const filtersWithScopes = filterScopes.map(scope => ({
      ...filters[scope.filterId],
      chartsInScope: scope.chartsInScope,
      tabsInScope: scope.tabsInScope,
    }));
    dispatch({
      type: SET_IN_SCOPE_STATUS_OF_FILTERS,
      filterConfig: filtersWithScopes,
    });
    const metadata = cloneDeep(getState().dashboardInfo.metadata);
    const filterConfig =
      (metadata.native_filter_configuration as FilterConfiguration) || [];
    const mergedFilterConfig = filterConfig.map(filter => {
      const filterWithScope = filtersWithScopes.find(
        scope => scope.id === filter.id,
      );
      if (!filterWithScope) {
        return filter;
      }
      return {
        ...filter,
        chartsInScope: filterWithScope.chartsInScope,
        tabsInScope: filterWithScope.tabsInScope,
      };
    });
    metadata.native_filter_configuration = mergedFilterConfig;
    dispatch(
      dashboardInfoChanged({
        metadata,
      }),
    );
  };

type BootstrapData = {
  nativeFilters: {
    filters: Filters;
    filtersState: object;
  };
};

export interface SetBootstrapData {
  type: typeof HYDRATE_DASHBOARD;
  data: BootstrapData;
}

export const SET_FOCUSED_NATIVE_FILTER = 'SET_FOCUSED_NATIVE_FILTER';
export interface SetFocusedNativeFilter {
  type: typeof SET_FOCUSED_NATIVE_FILTER;
  id: string;
}
export const UNSET_FOCUSED_NATIVE_FILTER = 'UNSET_FOCUSED_NATIVE_FILTER';
export interface UnsetFocusedNativeFilter {
  type: typeof UNSET_FOCUSED_NATIVE_FILTER;
}

export function setFocusedNativeFilter(id: string): SetFocusedNativeFilter {
  return {
    type: SET_FOCUSED_NATIVE_FILTER,
    id,
  };
}
export function unsetFocusedNativeFilter(): UnsetFocusedNativeFilter {
  return {
    type: UNSET_FOCUSED_NATIVE_FILTER,
  };
}

export const SET_HOVERED_NATIVE_FILTER = 'SET_HOVERED_NATIVE_FILTER';
export interface SetHoveredNativeFilter {
  type: typeof SET_HOVERED_NATIVE_FILTER;
  id: string;
}
export const UNSET_HOVERED_NATIVE_FILTER = 'UNSET_HOVERED_NATIVE_FILTER';
export interface UnsetHoveredNativeFilter {
  type: typeof UNSET_HOVERED_NATIVE_FILTER;
}

export function setHoveredNativeFilter(id: string): SetHoveredNativeFilter {
  return {
    type: SET_HOVERED_NATIVE_FILTER,
    id,
  };
}
export function unsetHoveredNativeFilter(): UnsetHoveredNativeFilter {
  return {
    type: UNSET_HOVERED_NATIVE_FILTER,
  };
}

export const SET_HOVERED_CHART_CUSTOMIZATION =
  'SET_HOVERED_CHART_CUSTOMIZATION';
export interface SetHoveredChartCustomization {
  type: typeof SET_HOVERED_CHART_CUSTOMIZATION;
  id: string;
}
export const UNSET_HOVERED_CHART_CUSTOMIZATION =
  'UNSET_HOVERED_CHART_CUSTOMIZATION';
export interface UnsetHoveredChartCustomization {
  type: typeof UNSET_HOVERED_CHART_CUSTOMIZATION;
}

export function setHoveredChartCustomization(
  id: string,
): SetHoveredChartCustomization {
  return {
    type: SET_HOVERED_CHART_CUSTOMIZATION,
    id,
  };
}
export function unsetHoveredChartCustomization(): UnsetHoveredChartCustomization {
  return {
    type: UNSET_HOVERED_CHART_CUSTOMIZATION,
  };
}

export const UPDATE_CASCADE_PARENT_IDS = 'UPDATE_CASCADE_PARENT_IDS';
export interface UpdateCascadeParentIds {
  type: typeof UPDATE_CASCADE_PARENT_IDS;
  id: string;
  parentIds: string[];
}
export function updateCascadeParentIds(
  id: string,
  parentIds: string[],
): UpdateCascadeParentIds {
  return {
    type: UPDATE_CASCADE_PARENT_IDS,
    id,
    parentIds,
  };
}

export type AnyFilterAction =
  | SetNativeFiltersConfigBegin
  | SetNativeFiltersConfigComplete
  | SetNativeFiltersConfigFail
  | SetInScopeStatusOfFilters
  | SetBootstrapData
  | SetFocusedNativeFilter
  | UnsetFocusedNativeFilter
  | SetHoveredNativeFilter
  | UnsetHoveredNativeFilter
  | SetHoveredChartCustomization
  | UnsetHoveredChartCustomization
  | UpdateCascadeParentIds;
