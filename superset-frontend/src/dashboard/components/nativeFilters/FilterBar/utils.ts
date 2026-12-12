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
  DataMask,
  DataMaskStateWithId,
  ExtraFormData,
  Filter,
  FilterState,
  NativeFilterTarget,
} from '@superset-ui/core';
import { isEqual } from 'lodash-es';
import { useSelector } from 'react-redux';
import { createSelector } from '@reduxjs/toolkit';
import { areObjectsEqual } from 'src/reduxUtils';
import { testWithId } from 'src/utils/testUtils';
import { RootState } from 'src/dashboard/types';
import { withChartDisplayLabels } from 'src/dashboard/util/withChartDisplayLabels';
import { FilterElement } from './FilterControls/types';

export const getOnlyExtraFormData = (
  data: DataMaskStateWithId,
  filterIds?: Set<string>,
): Record<string, ExtraFormData | undefined> =>
  Object.values(data).reduce<Record<string, ExtraFormData | undefined>>(
    (prev, next) => {
      // If filterIds is provided, only include those filters
      if (filterIds && !filterIds.has(next.id)) return prev;
      return { ...prev, [next.id]: next.extraFormData };
    },
    {},
  );

/**
 * Whether a filter value carries no selection.
 *
 * `null` is a cleared value and `undefined` an uninitialized one, and a range
 * filter spells both as an all-null pair, so an array of nothing but nulls is
 * empty too. Every caller that asks "does this filter have a value" has to
 * agree on this, or one of them reads a staged `[null, null]` as a selection.
 */
export const isEmptyFilterValue = (value: unknown) =>
  value === null ||
  value === undefined ||
  (Array.isArray(value) && value.every(item => item === null));

export const checkIsMissingRequiredValue = (
  filter: FilterElement,
  filterState?: FilterState,
) => {
  // Only `enableEmptyFilter` ("Filter value is required") makes a value
  // mandatory. `defaultToFirstItem` merely seeds an initial selection, so a
  // filter cleared by the user must stay clearable, with Apply enabled.
  const isRequired = !!filter.controlValues?.enableEmptyFilter;

  if (!isRequired) return false;

  // TODO: this property should be unhardcoded
  return isEmptyFilterValue(filterState?.value);
};

export const checkIsValidateError = (dataMask: DataMaskStateWithId) => {
  const values = Object.values(dataMask);
  return values.every(value => value.filterState?.validateStatus !== 'error');
};

/**
 * The required filters that are holding Apply back because they have no value.
 *
 * For filters that may have been auto-applied (e.g. requiredFirst filters),
 * both the selected and the applied state are checked, to avoid false
 * positives while the filter bar is still initializing.
 */
export const getMissingRequiredFilters = (
  dataMaskSelected: DataMaskStateWithId,
  dataMaskApplied: DataMaskStateWithId,
  filters: Filter[],
) =>
  filters.filter(filter => {
    const selectedDataMask = dataMaskSelected?.[filter?.id];
    const selectedState = selectedDataMask?.filterState;
    const appliedState = dataMaskApplied?.[filter?.id]?.filterState;

    // If filter has value in selected state, it's not missing
    if (!isEmptyFilterValue(selectedState?.value)) {
      return false;
    }

    // If filter is not in selected state at all (not initialized yet),
    // check if it was auto-applied and has value in applied state
    // This handles the case where auto-applied filters haven't synced to selected yet
    if (!selectedDataMask) {
      if (!isEmptyFilterValue(appliedState?.value)) {
        return false; // Not missing, it's auto-applied
      }
    }

    // Otherwise, check if it's actually a required filter with missing value
    // This includes cases where user explicitly cleared the value
    // (selectedDataMask exists but value is undefined)
    return checkIsMissingRequiredValue(filter, selectedState);
  });

/**
 * Whether Apply is blocked by the filters, and which required filters are
 * blocking it.
 *
 * Both answers come from one pass so they cannot disagree: the set of filters
 * whose required values are checked depends on where the pending changes are,
 * and a caller that wants to name the blockers has to use the same set.
 *
 * `missingRequiredFilters` is empty when there is nothing staged to apply,
 * since "these filters need a value before the changes can be applied" would
 * then describe changes that do not exist.
 */
export const getApplyState = (
  dataMaskSelected: DataMaskStateWithId,
  dataMaskApplied: DataMaskStateWithId,
  filtersInScope: Filter[],
  allFilters?: Filter[],
): { isDisabled: boolean; missingRequiredFilters: Filter[] } => {
  const selectedExtraFormData = getOnlyExtraFormData(dataMaskSelected);
  const appliedExtraFormData = getOnlyExtraFormData(dataMaskApplied);

  // Check for changes. ignoreUndefined drops empty keys on both sides so that
  // a filter present in Selected with a real value but absent (or undefined)
  // in Applied is correctly detected as a change.
  const dataEqual = areObjectsEqual(
    selectedExtraFormData,
    appliedExtraFormData,
    { ignoreUndefined: true },
  );

  // Determine which filters to validate for required values
  const inScopeFilterIds = new Set(filtersInScope.map(f => f.id));

  // Check if changes are in-scope or out-of-scope
  const hasInScopeChanges = filtersInScope.some(filter => {
    const selected = selectedExtraFormData[filter.id];
    const applied = appliedExtraFormData[filter.id];
    return !isEqual(selected, applied);
  });

  // Determine which filters to validate for required values
  const hasOutOfScopeChanges =
    !hasInScopeChanges &&
    allFilters?.some(filter => {
      if (inScopeFilterIds.has(filter.id)) return false;
      const selected = selectedExtraFormData[filter.id];
      const applied = appliedExtraFormData[filter.id];
      return !isEqual(selected, applied);
    });

  const shouldValidateAllRequired =
    hasOutOfScopeChanges && allFilters && allFilters.length > 0;
  const filtersToValidateRequired = shouldValidateAllRequired
    ? allFilters
    : filtersInScope;

  // Check if any required filter is missing a value. The error that comes with
  // it is drawn on the control, which may be folded away under "More filters",
  // so Apply is the only place left to say which filter it belongs to.
  const missingRequiredFilters = dataEqual
    ? []
    : getMissingRequiredFilters(
        dataMaskSelected,
        dataMaskApplied,
        filtersToValidateRequired,
      );
  return {
    isDisabled:
      // If no changes at all, Apply should be disabled
      dataEqual ||
      !checkIsValidateError(dataMaskSelected) ||
      missingRequiredFilters.length > 0,
    missingRequiredFilters,
  };
};

export const checkIsApplyDisabled = (
  dataMaskSelected: DataMaskStateWithId,
  dataMaskApplied: DataMaskStateWithId,
  filtersInScope: Filter[],
  allFilters?: Filter[],
) =>
  getApplyState(dataMaskSelected, dataMaskApplied, filtersInScope, allFilters)
    .isDisabled;

const chartsVerboseMapSelector = createSelector(
  [
    (state: RootState) => state.sliceEntities.slices,
    (state: RootState) => state.datasources,
  ],
  (slices, datasources) =>
    Object.keys(slices).reduce((chartsVerboseMaps, chartId) => {
      const numericChartId = Number(chartId);
      const chartDatasource = slices[numericChartId]?.form_data?.datasource
        ? datasources[slices[numericChartId].form_data.datasource]
        : undefined;
      return {
        ...chartsVerboseMaps,
        [chartId]: chartDatasource
          ? withChartDisplayLabels(chartDatasource, chartId).verbose_map
          : {},
      };
    }, {}),
);

export const useChartsVerboseMaps = () =>
  useSelector<RootState, { [chartId: string]: Record<string, string> }>(
    chartsVerboseMapSelector,
  );

const hasFilterValue = (value: unknown): boolean =>
  value !== undefined && value !== null;

/**
 * Determines which filters should be applied when the Apply button is clicked.
 *
 * Out-of-scope filters are applied only when they hold a value, so an
 * uninitialized control on another tab cannot wipe its applied selection.
 * `forceApplyIds` overrides that for filters whose cleared value is
 * intentional, such as descendants cleared by a parent filter change.
 */
export const getFiltersToApply = (
  dataMaskSelected: DataMaskStateWithId,
  inScopeFilterIds: Set<string>,
  forceApplyIds: ReadonlySet<string> = new Set(),
): string[] =>
  Object.entries(dataMaskSelected)
    .filter(([filterId, dataMask]) => {
      if (!dataMask) return false;

      const isInScope = inScopeFilterIds.has(filterId);
      const hasValue = hasFilterValue(dataMask.filterState?.value);

      // Apply if in-scope OR if out-of-scope with a value
      return isInScope || hasValue || forceApplyIds.has(filterId);
    })
    .map(([filterId]) => filterId);

export type AppliedFilterLogEntry = {
  id: string;
  name?: string;
  hasValue: boolean;
};

/**
 * Build the `change_dashboard_filter` payload for filters about to be applied.
 *
 * Records the filter id, display name, and whether a value is selected. The
 * selected value itself is omitted because filter values can contain personal
 * data and this event is written to the logs table.
 */
export const getAppliedFilterLogPayload = (
  filterIds: string[],
  filtersById: Record<string, { name?: string } | undefined>,
  dataMaskSelected: DataMaskStateWithId,
): AppliedFilterLogEntry[] =>
  filterIds.flatMap(filterId => {
    const filter = filtersById[filterId];
    if (!filter) {
      return [];
    }
    const value = dataMaskSelected[filterId]?.filterState?.value;
    return [
      {
        id: filterId,
        name: filter.name,
        hasValue: hasFilterValue(value),
      },
    ];
  });

// Only `true` marks a filter as required first. Stored dashboard metadata can
// hold other values (e.g. `{}`), which must not count as enabled.
export const isRequiredFirst = (filter: Pick<Filter, 'requiredFirst'>) =>
  filter.requiredFirst === true;

// A filter flagged `controlValues.applyInstantly` commits every change without
// the filter bar's Apply button. A value set without its extraFormData is still
// being resolved and is skipped; clearing the value commits right away.
export const shouldApplyInstantly = (
  filter: Pick<Filter, 'controlValues'>,
  appliedDataMask: Partial<DataMask> | undefined,
  dataMask: Partial<DataMask>,
) =>
  !!filter.controlValues?.applyInstantly &&
  !isEqual(appliedDataMask?.filterState?.value, dataMask.filterState?.value) &&
  (dataMask.filterState?.value === undefined ||
    Object.keys(dataMask.extraFormData || {}).length > 0);

export const FILTER_BAR_TEST_ID = 'filter-bar';
export const getFilterBarTestId = testWithId(FILTER_BAR_TEST_ID);

/**
 * Reduce a chart-customization target to just its datasource binding, dropping
 * the selected column(s) on a "clear all". The datasourceType MUST survive the
 * clear: dropping it would silently rebind a semantic view to the regular
 * dataset that shares its numeric id on the next resolution (sc-111089). Absent
 * type is omitted rather than emitted as undefined, matching a regular dataset.
 */
export const clearedCustomizationTarget = (
  target?: Partial<NativeFilterTarget>,
): Partial<NativeFilterTarget> => ({
  datasetId: target?.datasetId,
  ...(target?.datasourceType ? { datasourceType: target.datasourceType } : {}),
});
