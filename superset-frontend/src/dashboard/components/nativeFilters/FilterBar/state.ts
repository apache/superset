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
import { useSelector } from 'react-redux';
import {
  DataMaskState,
  DataMaskStateWithId,
  DataMaskWithId,
  Filter,
  Filters,
} from '@superset-ui/core';
import { useEffect, useMemo, useState } from 'react';
import { ChartsState, RootState } from 'src/dashboard/types';
import {
  NATIVE_FILTER_PREFIX,
  CHART_CUSTOMIZATION_PREFIX,
  LEGACY_GROUPBY_PREFIX,
  isNativeFilter,
} from '../FiltersConfigModal/utils';
import { useFilterConfiguration } from '../state';
import { isRequiredFirst } from './utils';

export const useFilters = () => {
  const preselectedNativeFilters = useSelector<any, Filters>(
    state => state.dashboardState?.preselectNativeFilters,
  );
  // Display-only localized filter names (SIP-161), keyed by filter id, from the
  // dashboard API. Overlaid onto each filter's `localizedName` here -- the seam
  // the filter bar and filter cards actually render from -- so labels can
  // prefer it. The canonical `name` in json_metadata is untouched and stays
  // what edits, saves and cross-filter identity keys operate on.
  const localizedNativeFilterNames = useSelector<
    RootState,
    Record<string, string> | null | undefined
  >(state => state.dashboardInfo?.localized_native_filter_names);
  const filterConfiguration = useFilterConfiguration();

  return useMemo(
    () =>
      filterConfiguration.reduce((acc, filter: Filter) => {
        const localizedName = localizedNativeFilterNames?.[filter.id];
        return {
          ...acc,
          [filter.id]: {
            ...filter,
            preselect: preselectedNativeFilters?.[filter.id],
            ...(localizedName ? { localizedName } : {}),
          },
        };
      }, {} as Filters),
    [filterConfiguration, preselectedNativeFilters, localizedNativeFilterNames],
  );
};

export const useNativeFiltersDataMask = () => {
  const dataMask = useSelector<RootState, DataMaskStateWithId>(
    state => state.dataMask,
  );

  const filteredMask = useMemo(
    () =>
      Object.values(dataMask)
        .filter((item: DataMaskWithId) => isNativeFilter(String(item.id)))
        .reduce(
          (prev, next: DataMaskWithId) => ({ ...prev, [next.id]: next }),
          {},
        ) as DataMaskStateWithId,
    [dataMask],
  );

  return filteredMask;
};

export const useAllAppliedDataMask = () => {
  const dataMask = useSelector<RootState, DataMaskStateWithId>(
    state => state.dataMask,
  );

  const allAppliedMask = useMemo(
    () =>
      Object.values(dataMask)
        .filter((item: DataMaskWithId) => {
          const id = String(item.id);
          return (
            id.startsWith(NATIVE_FILTER_PREFIX) ||
            id.startsWith(CHART_CUSTOMIZATION_PREFIX) ||
            id.startsWith(LEGACY_GROUPBY_PREFIX)
          );
        })
        .reduce(
          (prev, next: DataMaskWithId) => ({ ...prev, [next.id]: next }),
          {},
        ) as DataMaskStateWithId,
    [dataMask],
  );

  return allAppliedMask;
};

export const useFilterUpdates = (
  dataMaskSelected: DataMaskState,
  setDataMaskSelected: (arg0: (arg0: DataMaskState) => void) => void,
) => {
  const filters = useFilters();
  const dataMaskApplied = useNativeFiltersDataMask();
  useEffect(() => {
    Object.keys(dataMaskSelected).forEach(selectedId => {
      const isChartCustomizationItem =
        String(selectedId).startsWith(CHART_CUSTOMIZATION_PREFIX) ||
        String(selectedId).startsWith(LEGACY_GROUPBY_PREFIX);
      if (!isChartCustomizationItem && !filters[selectedId]) {
        setDataMaskSelected(draft => {
          delete draft[selectedId];
        });
      }
    });
  }, [dataMaskApplied, dataMaskSelected, filters, setDataMaskSelected]);
};

// Prefer loading charts first, but do not let slow charts block filters.
export const useInitialization = () => {
  const [isInitialized, setIsInitialized] = useState<boolean>(false);
  const filters = useFilters();
  const charts = useSelector<RootState, ChartsState>(state => state.charts);

  useEffect(() => {
    if (isInitialized) {
      return undefined;
    }

    // Start one deadline per mount without restarting it for chart updates.
    const filterTimeout = setTimeout(() => setIsInitialized(true), 1000);
    return () => clearTimeout(filterTimeout);
  }, [isInitialized]);

  // We need to know how much charts now shown on dashboard to know how many of all charts should be loaded
  let numberOfLoadingCharts = 0;
  if (!isInitialized) {
    numberOfLoadingCharts = document.querySelectorAll(
      '[data-ui-anchor="chart"]',
    ).length;
  }
  useEffect(() => {
    if (isInitialized) {
      return;
    }

    if (
      Object.values(filters).some(
        filter => 'requiredFirst' in filter && isRequiredFirst(filter),
      )
    ) {
      setIsInitialized(true);
      return;
    }

    const numberOfLoadedCharts = Object.values(charts).filter(
      ({ chartStatus }) => chartStatus !== 'loading',
    ).length;
    if (
      numberOfLoadingCharts > 0 &&
      numberOfLoadedCharts >= numberOfLoadingCharts
    ) {
      setIsInitialized(true);
    }
  }, [charts, filters, isInitialized, numberOfLoadingCharts]);

  return isInitialized;
};
