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
import { ensureIsArray, Filter } from '@superset-ui/core';
import { useSelector } from 'react-redux';
import { useMemo } from 'react';
import { createSelector } from '@reduxjs/toolkit';
import { RootState } from 'src/dashboard/types';
import { FilterElement } from '../FilterBar/FilterControls/types';

const EMPTY_ARRAY: Filter[] = [];

const makeSelectFilterDependencies = (filterDependencyIds: string[]) =>
  createSelector(
    (state: RootState) => state.nativeFilters.filters,
    // Display-only localized filter names (SIP-161), keyed by filter id. The
    // card shows parent (dependency) names, so overlay `localizedName` here too
    // -- mirroring the filter bar's `useFilters` seam. The canonical `name` the
    // slice carries is left untouched.
    (state: RootState) => state.dashboardInfo?.localized_native_filter_names,
    (filters, localizedNativeFilterNames): Filter[] => {
      if (filterDependencyIds.length === 0) {
        return EMPTY_ARRAY;
      }
      return filterDependencyIds
        .map(id => {
          const filter = filters[id] as Filter;
          if (!filter) {
            return filter;
          }
          const localizedName = localizedNativeFilterNames?.[id];
          return localizedName ? { ...filter, localizedName } : filter;
        })
        .filter(Boolean);
    },
  );

export const useFilterDependencies = (filter: FilterElement) => {
  const filterDependencyIds = ensureIsArray(filter.cascadeParentIds ?? []);

  const selectFilterDependencies = useMemo(
    () => makeSelectFilterDependencies(filterDependencyIds),
    [filterDependencyIds.join(',')],
  );

  return useSelector(selectFilterDependencies);
};
